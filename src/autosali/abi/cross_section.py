"""离线横截面输入。只接收宿主已取得的公开目录、分钟环和资金费收件，不授予执行权。"""

from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from decimal import Context, Decimal, localcontext
from itertools import pairwise

from autosali.market_universe import SPEC, _catalog, _spec
from autosali.settings import Rejected
from autosali.updates.payload import fields, require, sha

from .contracts import DAY, Grid, symbols
from .market_batch import FeeRead, _minute
from .market_input import FREEZE, ISSUE, MAX_BARS, MINUTE, encode
from .public_funding import funding_at
from .public_minutes import MinuteCache, PublicMinute

_EXACT = Context(prec=128)
_COLUMNS = [
    "open_ms",
    "open",
    "high",
    "low",
    "close",
    "volume_contracts",
    "volume_quote",
    "confirmed",
    "received_ms",
    "ready_ms",
]
_IDENTITY = [
    "ordered_public_ids",
    "rank_ids",
    "excluded_by_reason",
    "missing_by_reason",
    "snapshot_id",
    "catalog_digest",
    "feature_digest",
    "receipt_digest",
]


@dataclass(frozen=True, slots=True)
class HistoryPlan:
    grid: Grid
    minutes: int
    min_active: int
    active_suffix: int
    min_quote_usdt: int
    funding_min_age_ms: int
    funding_window_ms: int
    funding_max_age_ms: int
    rank_slots: int
    capacity_slots: int
    monthly_slots: int

    def __post_init__(self):
        require(
            type(self.grid) is Grid
            and DAY % self.grid.step == 0
            and self.grid.last_offset_ms == DAY - self.grid.step
            and all(type(v) is int for k, v in asdict(self).items() if k != "grid")
            and self.grid.step // MINUTE < self.minutes <= MAX_BARS
            and 1 <= self.active_suffix <= self.min_active <= self.minutes
            and 0 < self.min_quote_usdt <= 10**32
            and 60 * MINUTE <= self.funding_min_age_ms <= self.funding_max_age_ms < 10**13
            and 0 < self.funding_window_ms <= 31 * DAY
            and all(1 <= n <= 1024 for n in self.depths),
            "横截面日历、窗口、成交额或资金费滞后不支持",
        )

    @property
    def depths(self):
        return self.rank_slots, self.capacity_slots, self.monthly_slots

    @property
    def digest(self):
        return sha(encode(asdict(self)))

    @classmethod
    def from_requirements(cls, raw, *, funding_window_ms, funding_max_age_ms):
        """只翻译输入需求，研究材料的身份及权限字段不能作为宿主确认。"""
        require(type(raw) is dict, "缺少需求声明")
        c, m = raw.get("clock"), raw.get("market_input")
        fields(
            m,
            "minute_interval_ms",
            "confirmed_history",
            "prior_close_or_state",
            "active_minute_threshold_1440",
            "active_suffix",
            "min_volume_quote_24h",
            "quote_ccy",
            "btc_rank_history_15m",
            "capacity_history_15m",
            "liquidity_history_15m",
            "min_coverage",
            "columns",
            "funding",
            "group_identity",
        )
        require(
            type(c) is dict
            and c.get("time_unit") == "unix_ms_utc"
            and c.get("step_seconds") == 15 * 60
            and encode(
                [
                    c.get("last_closed_open_offset_ms"),
                    c.get("last_closed_end_offset_ms"),
                    c.get("group_ready_offset_ms_inclusive"),
                    c.get("issue_offset_ms_half_open"),
                ]
            )
            == encode([-2 * MINUTE, -MINUTE, [-MINUTE, -FREEZE], [-ISSUE, 0]])
            and encode([m["minute_interval_ms"], m["confirmed_history"], m["min_coverage"]])
            == encode([MINUTE, DAY // MINUTE, 1])
            and m["quote_ccy"] == "USDT"
            and m["prior_close_or_state"] is True
            and m["columns"] == _COLUMNS
            and m["group_identity"] == _IDENTITY
            and m["funding"] == ["funding_ts_ms", "rate_bp", "published_ms", "received_ms"],
            "行情时钟、覆盖率、单位或必需字段不符",
        )
        return cls(
            Grid(c["step_seconds"], c.get("latest_slot_ms")),
            m["confirmed_history"],
            m["active_minute_threshold_1440"],
            m["active_suffix"],
            m["min_volume_quote_24h"],
            c.get("funding_min_age_ms"),
            funding_window_ms,
            funding_max_age_ms,
            m["btc_rank_history_15m"],
            m["capacity_history_15m"],
            m["liquidity_history_15m"],
        )


@dataclass(frozen=True, slots=True)
class Settlement:
    funding_ts_ms: int
    rate_bp: Decimal
    # 匿名历史接口没有独立发布时间。不能从结算或收包时间反推。
    published_ms: int | None
    received_ms: int
    ready_ms: int
    uncertainty_ms: int


@dataclass(frozen=True, slots=True)
class FundingCalendar:
    """由宿主独立核实的历史结算安排。变频按实际时点声明，不从已有记录推测间隔。"""

    symbol: str
    start_exclusive_ms: int
    end_inclusive_ms: int
    expected_ms: tuple[int, ...]
    received_ms: int
    ready_ms: int
    uncertainty_ms: int

    def check(self, name, start, end, cutoff):
        times = self.expected_ms
        require(
            self.symbol == name
            and type(times) is tuple
            and 1 <= len(times) <= 1024
            and all(
                type(t) is int
                for t in (
                    self.start_exclusive_ms,
                    self.end_inclusive_ms,
                    self.received_ms,
                    self.ready_ms,
                    self.uncertainty_ms,
                    *times,
                )
            )
            and self.start_exclusive_ms == start
            and self.end_inclusive_ms == end
            and start < times[0]
            and times[-1] <= end
            and all(a < b for a, b in pairwise(times))
            and 0 <= self.uncertainty_ms <= 1001
            and 10**12 <= self.received_ms - self.uncertainty_ms
            and self.received_ms <= self.ready_ms
            and self.ready_ms + self.uncertainty_ms <= cutoff,
            "结算日历错误、覆盖不全或迟到",
        )


def _settlements(plan, target, reads, calendar, name, cutoff):
    require(type(calendar) is FundingCalendar, "未独立核实资金费结算日历")
    end = target - plan.funding_min_age_ms
    start = end - plan.funding_window_ms
    calendar.check(name, start, end, cutoff)
    require(type(reads) in (tuple, list) and len(reads) <= 1024, "资金费序列不符")
    visible = {}
    for read in reads:
        require(type(read) is FeeRead and read.value.symbol == name, "资金费身份不符")
        fee = read.value
        if (
            fee.source == "history"
            and start < fee.funding_ms <= end
            and read.ready_ms + fee.uncertainty_ms <= cutoff
        ):
            group = visible.setdefault(fee.funding_ms, {})
            group[fee] = min(read.ready_ms, group.get(fee, read.ready_ms))
    require(tuple(sorted(visible)) == calendar.expected_ms, "历史资金费缺行或出现未核实结算")
    require(target - calendar.expected_ms[-1] <= plan.funding_max_age_ms, "末笔历史资金费已过期")
    result = []
    for stamp in calendar.expected_ms:
        group = visible[stamp]
        fee = funding_at(
            group,
            name,
            source="history",
            cutoff_ms=cutoff,
            max_age_ms=plan.funding_window_ms + plan.funding_min_age_ms,
        )
        result.append(
            Settlement(
                stamp,
                fee.realized_rate * 10000,
                None,
                fee.received_ms,
                group[fee],
                fee.uncertainty_ms,
            )
        )
    return tuple(result)


@dataclass(frozen=True, slots=True)
class Series:
    symbol: str
    spec_digest: str
    minutes: tuple[PublicMinute, ...]
    previous: PublicMinute | None
    prior_missing: str | None
    active: int
    quote_usdt: Decimal
    excluded: str | None
    settlements: tuple[Settlement, ...]
    calendar: FundingCalendar | None
    overlap_digest: str = ""

    @property
    def settlement(self):
        return self.settlements[-1] if self.settlements else None


@dataclass(frozen=True, slots=True)
class Observation:
    """保留当格全量键和可见端点。缺资格的键不压缩时间轴，不填成零收益。"""

    symbol: str
    spec_digest: str
    ranked: bool
    reference_close: Decimal
    close: Decimal
    slot_quote_usdt: Decimal
    next_prior: PublicMinute
    overlap_digest: str

    def proof(self):
        return (
            self.symbol,
            self.spec_digest,
            self.ranked,
            str(self.reference_close),
            str(self.close),
            str(self.slot_quote_usdt),
            _minute(self.next_prior),
            self.overlap_digest,
        )


@dataclass(frozen=True, slots=True)
class HistorySlot:
    target_ms: int
    plan_digest: str
    previous_id: str | None
    observations: tuple[Observation, ...]
    snapshot_id: str
    seal: str

    @property
    def digest(self):
        return sha(
            encode(
                (
                    self.target_ms,
                    self.plan_digest,
                    self.previous_id,
                    [x.proof() for x in self.observations],
                    self.snapshot_id,
                )
            )
        )


def _check_history(plan, target, history):
    require(type(history) is tuple and len(history) <= max(plan.depths), "历史窗口超限")
    digest = plan.digest
    for i, slot in enumerate(history):
        require(
            type(slot) is HistorySlot
            and slot.plan_digest == digest
            and slot.target_ms == target - (len(history) - i) * plan.grid.step
            and slot.digest == slot.seal
            and (not i or slot.previous_id == history[i - 1].seal),
            "前格历史跳号、顺序或声明不符",
        )


@dataclass(frozen=True, slots=True)
class Section:
    plan: HistoryPlan
    target_ms: int
    input_received_ms: int
    ready_ms: int
    uncertainty_ms: int
    ordered_public_ids: tuple[str, ...]
    excluded_by_reason: tuple[tuple[str, str], ...]
    missing_by_reason: tuple[tuple[str, str], ...]
    rows: tuple[Series, ...]
    history: tuple[HistorySlot, ...]
    catalog_digest: str
    feature_digest: str
    receipt_digest: str

    def __post_init__(self):
        represented = [r.symbol for r in self.rows if not r.excluded]
        represented.extend(k for k, _ in (*self.excluded_by_reason, *self.missing_by_reason))
        require(
            tuple(sorted(represented)) == self.ordered_public_ids
            and all(len(r.minutes) == self.plan.minutes for r in self.rows),
            "横截面键或窗口不完整",
        )

    @property
    def rank_ids(self):
        if self.missing_by_reason:
            return ()
        return tuple(r.symbol for r in self.rows if not r.excluded)

    def tradable_ids(self, eligible):
        """宿主单独提供已核验的可交易集合。绝不更改排名、公共快照或任何持仓。"""
        allowed = set(symbols(eligible, required=False))
        return tuple(s for s in self.rank_ids if s in allowed)

    @property
    def snapshot_id(self):
        return sha(
            encode(
                (
                    self.plan.digest,
                    self.target_ms,
                    self.ordered_public_ids,
                    self.rank_ids,
                    self.excluded_by_reason,
                    self.missing_by_reason,
                    self.catalog_digest,
                    self.feature_digest,
                    self.receipt_digest,
                    [x.seal for x in self.history],
                )
            )
        )

    @property
    def rank_history(self):
        return self.history[-self.plan.rank_slots :]

    @property
    def capacity_history(self):
        return self.history[-self.plan.capacity_slots :]

    @property
    def liquidity_history(self):
        current = datetime.fromtimestamp(self.target_ms // 1000, UTC)
        start = current.replace(day=1, hour=0, minute=0, second=0)
        return tuple(
            x
            for x in self.history[-self.plan.monthly_slots :]
            if x.target_ms >= int(start.timestamp()) * 1000
        )

    def next_history(self):
        """仅推进完整已冻结的格。冷启动先积累历史，不能据此提前签发。"""
        require(not self.missing_by_reason, "母集不完整，历史不可推进")
        step = self.plan.grid.step // MINUTE
        with localcontext(_EXACT):
            points = tuple(
                Observation(
                    r.symbol,
                    r.spec_digest,
                    r.excluded is None,
                    r.minutes[-step - 1].close,
                    r.minutes[-1].close,
                    sum(x.quote_volume for x in r.minutes[-step:]),
                    r.minutes[step - 1],
                    r.overlap_digest,
                )
                for r in self.rows
            )
        slot = HistorySlot(
            self.target_ms,
            self.plan.digest,
            self.history[-1].seal if self.history else None,
            points,
            self.snapshot_id,
            "",
        )
        return (*self.history, replace(slot, seal=slot.digest))[-max(self.plan.depths) :]

    def for_issue(self, *, now_ms, uncertainty_ms):
        require(self.rank_ids and not self.missing_by_reason, "横截面缺行或未入选")
        require(len(self.history) == max(self.plan.depths), "跨格历史尚不足")
        require(
            type(now_ms) is type(uncertainty_ms) is int
            and 0 <= uncertainty_ms <= 1001
            and self.target_ms - ISSUE <= now_ms - uncertainty_ms
            and now_ms + uncertainty_ms < self.target_ms,
            "不在可信签发窗内",
        )
        return self


def exclusion(plan, active, suffix_active, quote):
    if active < plan.min_active:
        return "insufficient_active_minutes"
    if not suffix_active:
        return "inactive_suffix"
    if quote < plan.min_quote_usdt:
        return "insufficient_quote_usdt"
    return None


def _series(plan, target, cutoff, spec, cache, carry, reads, calendar):
    name = spec["instId"]
    pin = sha(encode(spec))
    require(
        type(cache) is MinuteCache and cache.symbol == name and cache.matches_spec(spec),
        "分钟环缺失或规格不符",
    )
    begin = target - (plan.minutes + 1) * MINUTE
    prior = None
    reason = None
    if int(spec["listTime"]) > begin - MINUTE:
        reason = "listed_after_prior"
    elif carry is not None and carry.spec_digest == pin:
        prior = carry.next_prior
        require(
            prior.open_ms == begin - MINUTE
            and prior.symbol == name
            and prior.available_ms <= cutoff,
            "上格前收状态不符",
        )
    if reason:
        bars = cache.window(target, cutoff_ms=cutoff, length=plan.minutes)
    else:
        try:
            whole = cache.window(target, cutoff_ms=cutoff, length=plan.minutes + 1)
        except Rejected as exc:
            # 分钟环尚无分类错误码。只在缺少存储且有原格证据时接回前收，
            # 本格再次单独验证所有必需行。迟到、更正或未知错误均不得降级。
            if prior is None or str(exc) not in {
                "请求的分钟窗口长度无效",
                "请求的分钟窗口已淘汰",
                "公开分钟线窗口缺失",
            }:
                raise
            bars = cache.window(target, cutoff_ms=cutoff, length=plan.minutes)
        else:
            bars = whole[1:]
            if prior is None:
                prior = whole[0]
            else:
                require(prior._same_trade(whole[0]), "前收与上格分钟线冲突")
    active = sum(x.contracts > 0 for x in bars)
    quote = sum(x.quote_volume for x in bars)
    excluded = exclusion(plan, active, all(x.contracts for x in bars[-plan.active_suffix :]), quote)
    fees = () if excluded else _settlements(plan, target, reads, calendar, name, cutoff)
    require(not fees or fees[0].funding_ts_ms >= int(spec["listTime"]), "结算早于上市")
    return Series(
        name,
        pin,
        bars,
        prior,
        reason,
        active,
        quote,
        excluded,
        fees,
        None if excluded else calendar,
    )


def _proof(row, carry, step):
    minutes = tuple(map(_minute, row.minutes))
    prior = _minute(row.previous) if row.previous else None
    values = [x[:10] for x in minutes]
    prefix = sha(encode(values[:-step]))
    if carry and carry.spec_digest == row.spec_digest:
        require(prefix == carry.overlap_digest, "跨格窗口重叠行情冲突")
    features = (
        row.symbol,
        row.spec_digest,
        row.prior_missing,
        prior[:10] if prior else None,
        prefix,
        values[-step:],
        [(f.funding_ts_ms, str(f.rate_bp)) for f in row.settlements],
    )
    receipts = (
        row.symbol,
        prior[10:] if prior else None,
        [x[10:] for x in minutes],
        [(f.published_ms, f.received_ms, f.ready_ms, f.uncertainty_ms) for f in row.settlements],
        asdict(row.calendar) if row.calendar else None,
    )
    return sha(encode(features)), sha(encode(receipts)), sha(encode(values[step:]))


def freeze_section(
    plan, target_ms, *, market, minutes, funding, calendars, history=(), ready_ms, uncertainty_ms
):
    """按公开目录独立冻结。ready_ms 为宿主实测的整组就绪时刻，不能用截止线代填。"""
    require(
        type(plan) is HistoryPlan and plan.grid.accepts(target_ms) and 10**12 < target_ms < 10**13,
        "横截面目标或日历不符",
    )
    require(
        type(ready_ms) is type(uncertainty_ms) is int
        and 0 <= uncertainty_ms <= 1001
        and target_ms - MINUTE <= ready_ms - uncertainty_ms
        and ready_ms + uncertainty_ms <= target_ms - FREEZE,
        "整组就绪时刻不可信",
    )
    cutoff = ready_ms - uncertainty_ms
    _check_history(plan, target_ms, history)
    carry = {p.symbol: p for p in history[-1].observations} if history else {}
    entries, catalog = _catalog(market, "okx-public", target_ms)
    require(
        catalog[1] - catalog[3] >= target_ms - plan.grid.step and catalog[2] + catalog[3] <= cutoff,
        "公开目录尚不可用或已陈旧",
    )
    names = symbols(
        tuple(
            sorted(
                k
                for k, v in entries.items()
                if k.endswith("-USDT-SWAP") or v.get("settleCcy") == "USDT"
            )
        )
    )
    first = target_ms - (plan.minutes + 1) * MINUTE
    rows, excluded, missing, features, receipts = [], [], [], [], []
    last_received = catalog[1]
    for name in names:
        raw = entries[name]
        try:
            expiry = raw.get("expTime")
            if raw.get("state") in ("suspend", "preopen", "test") or (
                type(expiry) is str and expiry.isascii() and expiry.isdigit() and len(expiry) == 13
            ):
                excluded.append((name, "not_live_or_expiring"))
                continue
            if raw.get("instCategory") == "2":
                excluded.append((name, "not_crypto"))
                continue
            spec = dict(zip(SPEC, _spec(raw, target_ms), strict=True))
            if int(spec["listTime"]) > first:
                excluded.append((name, "listed_after_window_start"))
                continue
            with localcontext(_EXACT):
                row = _series(
                    plan,
                    target_ms,
                    cutoff,
                    spec,
                    minutes.get(name),
                    carry.get(name),
                    funding.get(name, ()),
                    calendars.get(name),
                )
            f, receipt, overlap = _proof(row, carry.get(name), plan.grid.step // MINUTE)
        except Rejected as exc:
            missing.append((name, str(exc)))
            continue
        rows.append(replace(row, overlap_digest=overlap))
        if row.excluded:
            excluded.append((name, row.excluded))
        last_received = max(
            last_received,
            max(x.received_ms for x in row.minutes),
            row.previous.received_ms if row.previous else 0,
            row.calendar.received_ms if row.calendar else 0,
            *(x.received_ms for x in row.settlements),
        )
        features.append(f)
        receipts.append(receipt)
    return Section(
        plan,
        target_ms,
        last_received,
        ready_ms,
        uncertainty_ms,
        names,
        tuple(excluded),
        tuple(missing),
        tuple(rows),
        history,
        catalog[0],
        sha(encode(features)),
        sha(encode((catalog[1:], receipts, ready_ms, uncertainty_ms))),
    )
