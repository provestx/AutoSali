"""宿主离线整组入口。只接已归一的 OHLC、合约张数、报价额、确认标志与独立时钟。

原始交易所回包必须先走 public_minutes，不得通过本入口补写面值、基础币量或接收时间。
所有输入按值冻结，任何缺口均在交给离线读取器之前拒绝。无注册、网络或交易路径。
"""

import hashlib
from dataclasses import dataclass
from decimal import Decimal, localcontext

import msgspec

from autosali.settings import Rejected
from autosali.updates.payload import require

from .contracts import symbols
from .cross_section import _EXACT, HistoryPlan, _settlements, exclusion
from .market_input import FREEZE, ISSUE, MINUTE, encode
from .pair_review import Journal


@dataclass(frozen=True, slots=True)
class Window:
    target_ms: int
    ordered_ids: tuple[str, ...]
    rank_ids: tuple[str, ...]
    exclusions: tuple[tuple[str, str], ...]
    open_ms: tuple[int, ...]
    values: tuple
    events: tuple
    digest: str


@dataclass(frozen=True, slots=True)
class Prepared:
    window: Window | None
    reason: str
    journal: Journal

    @property
    def protection(self):
        return self.journal.positions

    @property
    def trading_authority(self):
        return False


def _bars(plan, rows, count, prefix):
    require(type(rows) is tuple and len(rows) == count, "历史或当前分钟线缺行")
    require(type(prefix) is int and 0 <= prefix <= count - plan.minutes, "前置不可用范围有误")
    for i, row in enumerate(rows):
        if type(row) is not tuple or len(row) != 7:
            raise Rejected("分钟线字段异常")
        o, h, low, c, vol, q, confirmed = row
        # 档案通常整行 float。须逐列确认原生类型，混合整数走同样严格的检查。
        if not (
            type(o)
            is type(h)
            is type(low)
            is type(c)
            is type(vol)
            is type(q)
            is type(confirmed)
            is float
        ):
            require(all(type(v) is int or type(v) is float for v in row), "分钟线字段异常")
        if i < prefix:
            require(not any(row), "掩码与前置缺失记录冲突")
            continue
        # 对原生数的双边有序比较也排除 NaN 和无穷大，四价共享高低界。
        if not (
            confirmed == 1.0
            and 0.0 < low <= o <= h <= 1e32
            and low <= c <= h
            and ((0.0 < vol <= 1e32 and 0.0 < q <= 1e32) or vol == q == 0.0)
        ):
            require(all(0 <= v <= 1e32 for v in row), "分钟线字段异常")
            raise Rejected("未确认或分钟线数值异常")
    recent = rows[-plan.minutes :]
    return exclusion(
        plan,
        sum(r[4] > 0 for r in recent),
        all(r[4] > 0 for r in recent[-plan.active_suffix :]),
        sum(Decimal(str(r[5])) for r in recent),
    )


def _serialize(series):
    # 原协议用 Python 最短往返小数。msgspec 的指数记法及 1e−5 档小数点位置
    # 不同。遇到这些数值时整币回到原编码，不能直接替换总摘要算法。
    raw = msgspec.json.encode(series)
    if b"e" in raw or b"0.0000" in raw:
        return encode(series)
    return raw


def _digest(header, values, trailer):
    # 与 encode([*header, values, *trailer]) 字节一致。只接已核验的纯数值元组。
    state = hashlib.sha256()
    state.update(encode(header)[:-1])
    state.update(b",[")
    for i, series in enumerate(values):
        if i:
            state.update(b",")
        state.update(_serialize(series))
    state.update(b"],")
    state.update(encode(trailer)[1:])
    return state.hexdigest()


def prepare(
    journal,
    *,
    plan,
    target_ms,
    expected_ids,
    open_ms,
    rows,
    prior_unavailable,
    funding,
    calendars,
    received_ms,
    ready_ms,
    issued_ms,
    uncertainty_ms,
):
    """离线回放已确认的公开母集，不能传入账户可交易掩码代替独立名单。

    缺失前缀只能来自独立的不可用掩码。不得将当前窗口缺口或中间断档标成上市前。
    """
    require(type(journal) is Journal and type(plan) is HistoryPlan, "未核对回放计划或原库存")
    try:
        t, u = target_ms, uncertainty_ms
        require(
            plan.grid.accepts(t)
            and 10**12 <= t < 10**13
            and all(type(v) is int for v in (received_ms, ready_ms, issued_ms, u))
            and 0 <= u <= 1001
            and t - MINUTE <= received_ms - u
            and received_ms <= ready_ms
            and ready_ms + u <= t - FREEZE
            and t - ISSUE <= issued_ms - u
            and issued_ms + u < t,
            "时钟无效、过早或超时",
        )
        names = symbols(expected_ids)
        require(
            tuple(sorted(names)) == names
            and all(
                type(table) is dict and tuple(table) == names
                for table in (rows, prior_unavailable, funding, calendars)
            ),
            "全池名单缺失或错序",
        )
        count = plan.minutes + max(plan.depths) * plan.grid.step // MINUTE
        require(
            count <= 5760
            and type(open_ms) is tuple
            and len(open_ms) == count
            and all(type(v) is int for v in open_ms)
            and open_ms == tuple(range(t - (count + 1) * MINUTE, t - MINUTE, MINUTE)),
            "分钟时钟不连续或跨格",
        )
        values = tuple(rows[k] for k in names)
        events = []
        ranked, skipped = [], []
        with localcontext(_EXACT):
            for name, series in zip(names, values, strict=True):
                why = _bars(plan, series, count, prior_unavailable[name])
                if why:
                    skipped.append((name, why))
                    continue
                ranked.append(name)
                for e in _settlements(plan, t, funding[name], calendars[name], name, ready_ms):
                    require(e.funding_ts_ms % MINUTE == 0, "结算时刻未对齐")
                    events.append(
                        (
                            e.funding_ts_ms,
                            name,
                            str(e.rate_bp),
                            e.received_ms,
                            e.ready_ms,
                            e.uncertainty_ms,
                        )
                    )
        require(ranked, "没有符合资格的标的")
        events.sort()
        pin = _digest(
            [plan.digest, t, names, open_ms],
            values,
            [prior_unavailable, events, received_ms, ready_ms, issued_ms, u],
        )
        return Prepared(
            Window(t, names, tuple(ranked), tuple(skipped), open_ms, values, tuple(events), pin),
            "仅离线",
            journal,
        )
    except Rejected as exc:
        return Prepared(None, str(exc), journal)
