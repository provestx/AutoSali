"""全池共用一个截止时刻与摘要。仅输出有界数据帧，不调用任何预测或交易入口。"""

from dataclasses import asdict, dataclass
from decimal import Decimal

from autosali.market_universe import Universe
from autosali.settings import Rejected
from autosali.updates.payload import require, sha

from .market_frames import MAX_BATCH, MAX_FRAME, FrameSet
from .market_input import BATCH, ISSUE, encode
from .public_funding import Funding, funding_at
from .public_minutes import MinuteCache


@dataclass(frozen=True, slots=True)
class FeeRead:
    value: Funding
    ready_ms: int

    def __post_init__(self):
        require(
            type(self.value) is Funding
            and type(self.ready_ms) is int
            and self.value.received_ms <= self.ready_ms < 10**13,
            "资金费就绪时刻早于收包或无效",
        )


@dataclass(frozen=True, slots=True)
class Gap:
    symbol: str
    field: str
    reason: str


@dataclass(frozen=True, slots=True)
class Inspection:
    universe: Universe
    gaps: tuple[Gap, ...]
    batch: FrameSet | None

    @property
    def ready(self):
        return len(self.universe.members) - len({g.symbol for g in self.gaps})

    def for_issue(self, *, now_ms, uncertainty_ms):
        """同一校准时钟上，实际传递前复核时间。此候选不授予任何运行时或订单权限。"""
        t = self.universe.target_ms
        require(self.batch is not None and not self.gaps, "全池输入不完整")
        require(
            type(now_ms) is type(uncertainty_ms) is int
            and 0 <= uncertainty_ms <= 1001
            and t - ISSUE <= now_ms - uncertainty_ms
            and now_ms + uncertainty_ms < t,
            "未进入可信签发窗或已迟到",
        )
        return self.batch


def _header(pool, frames):
    return encode(
        {
            "schema": BATCH,
            "model_sha256": pool.plan.model_sha256,
            "market_input": pool.plan.declaration(),
            "input_sha256": pool.plan.digest,
            "universe": pool.proof(),
            "universe_sha256": pool.digest,
            "frames_sha256": [sha(frame) for frame in frames],
        }
    )


def _rate(reads, name, source, age, cutoff):
    visible = []
    ready = {}
    for read in reads:
        require(type(read) is FeeRead and read.value.symbol == name, "资金费输入合约错配")
        rate = read.value
        if rate.source == source and read.ready_ms + rate.uncertainty_ms <= cutoff:
            visible.append(rate)
            ready[rate] = min(ready.get(rate, read.ready_ms), read.ready_ms)
    item = funding_at(visible, name, source=source, cutoff_ms=cutoff, max_age_ms=age)
    return {k: format(v, "f") if type(v) is Decimal else v for k, v in asdict(item).items()} | {
        "ready_ms": ready[item]
    }


def _minute(row):
    # 十进制字符串保持真实交易所精度，零量与缺值分开。顺序由协议 COLUMNS 固定。
    return (
        row.open_ms,
        row.close_ms,
        format(row.open, "f"),
        format(row.high, "f"),
        format(row.low, "f"),
        format(row.close, "f"),
        format(row.contracts, "f"),
        format(row.base_volume, "f"),
        format(row.quote_volume, "f"),
        row.confirmed,
        row.received_ms,
        row.ready_ms,
        row.uncertainty_ms,
    )


def inspect_pool(pool, minutes, funding):
    """读取本次冻结的全量名单。缺任一必需字段时报告分币原因，绝不悄悄缩小截面。"""
    require(type(pool) is Universe and pool.members, "缺少当前目标的全池清单")
    frames, gaps = [], []
    size = 0
    for member in pool.members:
        name = member.symbol
        cache = minutes.get(name)
        rows = None
        try:
            require(
                type(cache) is MinuteCache
                and cache.symbol == name
                and cache.matches_spec(member.spec),
                "缺少对应合约缓存或公开规格已变化",
            )
            rows = cache.window(pool.target_ms, cutoff_ms=pool.cutoff_ms, length=pool.plan.minutes)
        except Rejected as exc:
            gaps.append(Gap(name, "minutes", str(exc)))
        observations = funding.get(name, ())
        rates = {}
        for source, age in pool.plan.funding:
            try:
                require(
                    type(observations) in (list, tuple) and len(observations) <= 1024,
                    "资金费观察序列格式错误或超限",
                )
                rates[source] = _rate(observations, name, source, age, pool.cutoff_ms)
            except Rejected as exc:
                gaps.append(Gap(name, source, str(exc)))
        if rows is not None and len(rates) == len(pool.plan.funding) and not gaps:
            frame = encode(
                {"symbol": name, "minutes": [_minute(r) for r in rows], "funding": rates}
            )
            size += len(frame) + 1
            require(len(frame) <= MAX_FRAME and size <= MAX_BATCH, "行情数据帧超出预算")
            frames.append(frame)
    if gaps:
        return Inspection(pool, tuple(gaps), None)
    batch = FrameSet(_header(pool, frames), tuple(frames))
    require(len(batch.header) <= MAX_FRAME and batch.size <= MAX_BATCH, "全池输入超出预算")
    return Inspection(pool, (), batch)
