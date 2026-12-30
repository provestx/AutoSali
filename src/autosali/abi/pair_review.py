"""配对意图的离线演练。只投影假设库存与回执，永不签发、提交、撤单或管理账户。

张数带方向，正多负空。面值为每张标的币数，金额为 USDT。容量只来自
对应方向的盘口张数，不接收模型容量预测。回执序号按每个演练腿单调递增。
只接受宿主提供的合成证据。本模块不核实身份签名、止损有效性或交易通道，
不计算杠杆、维持保证金、实际盈亏或资金费，不替代生产账本与原子事务。
"""

import json
import re
from dataclasses import asdict, dataclass, replace
from decimal import ROUND_CEILING, ROUND_FLOOR, Context, Decimal, localcontext
from math import gcd

from autosali.settings import Rejected
from autosali.updates.payload import decode, require, trusted

from .contracts import Grid, symbols

ZERO = Decimal(0)
_EXACT = Context(prec=192)
_FINAL = ("filled", "cancelled", "rejected")


def _number(value, *, signed=False):
    require(
        type(value) is Decimal
        and value.is_finite()
        and value.as_tuple().exponent >= -24
        and value.adjusted() < 24
        and (signed or value >= 0),
        "张数、价格或金额须为有界十进制数",
    )


def _id(group):
    require(type(group) is str and re.fullmatch("[A-Za-z0-9_.-]{1,64}", group), "配对标识无效")


def _time(t):
    return type(t) is int and 10**12 <= t < 10**13


@dataclass(frozen=True, slots=True)
class Leg:
    group: str
    symbol: str
    units: Decimal

    def __post_init__(self):
        _id(self.group)
        symbols((self.symbol,))
        _number(self.units, signed=True)


def _positions(rows):
    require(type(rows) is tuple and all(type(x) is Leg and x.units for x in rows), "持仓记录无效")
    symbols(tuple(x.symbol for x in rows), required=False)
    return {x.symbol: x for x in rows}


@dataclass(frozen=True, slots=True)
class PairIntent:
    legs: tuple[Leg, Leg]
    target_ms: int
    review_ms: int
    expires_ms: int
    reason: str
    replaces: str | None = None

    def __post_init__(self):
        require(type(self.legs) is tuple and len(self.legs) == 2, "必须明确给出两腿")
        a, b = self.legs
        require(
            type(a) is type(b) is Leg
            and a.symbol != b.symbol
            and a.group == b.group
            and (a.units == b.units == 0 or a.units < 0 < b.units or b.units < 0 < a.units),
            "配对两腿须同组、异币、方向相反或同时归零",
        )
        require(
            all(_time(t) for t in (self.target_ms, self.expires_ms, self.review_ms))
            and self.target_ms < self.expires_ms <= self.review_ms
            and type(self.reason) is str
            and 0 < len(self.reason.strip()) <= 160,
            "缺少决策依据或有效复评时刻",
        )
        if self.replaces is not None:
            _id(self.replaces)
            require(self.replaces != a.group and a.units, "换组须指定不同的原配对和新目标")


@dataclass(frozen=True, slots=True)
class Quote:
    symbol: str
    face: Decimal
    lot: Decimal
    minimum: Decimal
    tick: Decimal
    mark: Decimal
    bid: Decimal
    ask: Decimal
    bid_units: Decimal
    ask_units: Decimal
    fee_bps: Decimal
    slippage_bps: Decimal
    at_ms: int

    def __post_init__(self):
        symbols((self.symbol,))
        positive = (self.face, self.lot, self.minimum, self.tick, self.mark, self.bid, self.ask)
        for v in (*positive, self.bid_units, self.ask_units, self.fee_bps, self.slippage_bps):
            _number(v)
        with localcontext(_EXACT):
            require(
                min(positive) > 0
                and self.bid < self.ask
                and self.minimum % self.lot == 0
                and self.bid % self.tick == self.ask % self.tick == 0
                and max(self.fee_bps, self.slippage_bps) < 10000
                and _time(self.at_ms),
                "合约规格、报价或成本异常",
            )

    def side(self, signed):
        """买入向上、卖出向下取整至价格档。预留按标记与不利成交价较大者计算。"""
        buy = signed > 0
        raw = (
            self.ask * (1 + self.slippage_bps / 10000)
            if buy
            else self.bid * (1 - self.slippage_bps / 10000)
        )
        rounding = ROUND_CEILING if buy else ROUND_FLOOR
        price = (raw / self.tick).to_integral_value(rounding=rounding) * self.tick
        depth = self.ask_units if buy else self.bid_units
        fee = price * self.fee_bps / 10000
        drag = max(ZERO, price - self.mark if buy else self.mark - price)
        return price, depth, self.face * max(price, self.mark), self.face * (fee + drag)


@dataclass(frozen=True, slots=True)
class Limits:
    seats: int
    leg_bps: int
    gross_bps: int
    max_age_ms: int
    step_ms: int
    allow_increase: bool = False

    def __post_init__(self):
        require(
            all(type(n) is int for n in (self.seats, self.leg_bps, self.gross_bps, self.max_age_ms))
            and 1 <= self.seats <= 5
            and 0 < self.leg_bps <= self.gross_bps <= 10000
            and self.max_age_ms > 0
            and type(self.step_ms) is int
            and self.step_ms % 1000 == 0
            and type(self.allow_increase) is bool,
            "席位、名义上限或有效时间异常",
        )
        Grid(self.step_ms // 1000)


@dataclass(frozen=True, slots=True)
class Inventory:
    """离线测试的独立持仓与已核实覆盖张数，保护方向按所覆盖的持仓记。"""

    positions: tuple[Leg, ...]
    protected: tuple[Leg, ...]
    tradable: frozenset[str]
    equity: Decimal
    available: Decimal
    at_ms: int
    isolated: bool
    reconciled: bool
    risk_known: bool

    def __post_init__(self):
        _positions(self.positions)
        _positions(self.protected)
        require(type(self.tradable) is frozenset and _time(self.at_ms), "可交易集或库存时钟异常")
        symbols(tuple(self.tradable), required=False)
        _number(self.equity)
        _number(self.available)
        require(
            all(type(v) is bool for v in (self.isolated, self.reconciled, self.risk_known)),
            "核验状态缺失",
        )


@dataclass(frozen=True, slots=True)
class Ticket:
    """假设预留，不含账户、交易所委托或下单参数。filled 为累计绝对张数。"""

    leg: Leg
    lot: Decimal
    cycle: str
    target_ms: int
    reduce_only: bool
    reserved_ms: int
    sequence: int = 0
    status: str = "unknown"
    filled: Decimal = ZERO
    ack_ms: int = 0

    def __post_init__(self):
        _id(self.cycle)
        _number(self.lot)
        _number(self.filled)
        require(
            type(self.leg) is Leg
            and type(self.reduce_only) is bool
            and _time(self.target_ms)
            and _time(self.reserved_ms)
            and self.target_ms <= self.reserved_ms,
            "预留记录无效",
        )
        size = self.leg.units.copy_abs()
        with localcontext(_EXACT):
            require(
                self.lot > 0
                and size > 0
                and self.filled <= size
                and self.filled % self.lot == size % self.lot == 0,
                "累计成交量超出原量或不符合步长",
            )
        require(
            type(self.sequence) is int
            and type(self.ack_ms) is int
            and (
                self.sequence == self.ack_ms == 0
                and self.status == "unknown"
                and not self.filled
                or self.sequence > 0
                and _time(self.ack_ms)
                and self.ack_ms >= self.reserved_ms
                and self.status in ("open", "partial", "cancel_pending", *_FINAL)
                and (self.status == "filled") == (self.filled == size)
                and (self.status not in ("open", "rejected") or not self.filled)
                and (self.status != "partial" or self.filled > 0)
            ),
            "回执时序、状态或成交量冲突",
        )

    @property
    def key(self):
        return self.cycle, self.target_ms, self.leg.symbol

    @property
    def pending(self):
        return self.status not in _FINAL

    @property
    def remaining(self):
        with localcontext(_EXACT):
            return abs(self.leg.units) - self.filled if self.pending else ZERO


@dataclass(frozen=True, slots=True)
class Journal:
    """同一演练的库存、预留与终态均保留。重启须从外部已固定摘要的检查点还原。"""

    positions: tuple[Leg, ...] = ()
    tickets: tuple[Ticket, ...] = ()
    residual: tuple[str, ...] = ()

    def __post_init__(self):
        _positions(self.positions)
        require(
            type(self.tickets) is tuple
            and all(type(t) is Ticket for t in self.tickets)
            and len({t.key for t in self.tickets}) == len(self.tickets)
            and type(self.residual) is tuple
            and all(type(g) is str for g in self.residual)
            and set(self.residual) <= {x.group for x in self.positions},
            "预留重复或残腿记录不符",
        )

    @property
    def pending(self):
        return tuple(t for t in self.tickets if t.pending)

    def acknowledge(self, key, *, sequence, status, filled, ack_ms):
        """只应用累计成交增量。撤单请求不释放预留，重复回执不重复改变库存。"""
        old = next((t for t in self.tickets if t.key == key), None)
        require(old is not None, "回执没有对应预留")
        new = replace(old, sequence=sequence, status=status, filled=filled, ack_ms=ack_ms)
        # 待撤期间仍可能补到部分成交，不能丢数量或把待撤清回普通挂单。
        if old.status == "cancel_pending" and status == "partial":
            new = replace(new, status="cancel_pending")
        if sequence == old.sequence and new.status == old.status and filled == old.filled:
            return self
        require(
            old.pending
            and sequence > old.sequence
            and ack_ms >= old.ack_ms
            and filled >= old.filled
            and (old.status != "cancel_pending" or new.status in ("cancel_pending", *_FINAL)),
            "终态改写、倒序或冲突回执，须核清",
        )
        tickets = tuple(new if t == old else t for t in self.tickets)
        positions = _positions(self.positions)
        leg = old.leg
        before = positions.get(leg.symbol)
        require(not before or before.group == leg.group, "回执与持仓组错配")
        with localcontext(_EXACT):
            delta = (filled - old.filled).copy_sign(leg.units)
            units = (before.units if before else ZERO) + delta
            if delta and old.reduce_only:
                require(
                    before and before.units * delta < 0 and abs(delta) <= abs(before.units),
                    "减仓不得反手",
                )
            if units:
                positions[leg.symbol] = replace(leg, units=units)
            else:
                positions.pop(leg.symbol, None)
        residual = set(self.residual)
        cycle = [t for t in tickets if t.key[:2] == old.key[:2]]
        if (
            all(not t.pending for t in cycle)
            and any(t.filled for t in cycle)
            and any(t.status != "filled" for t in cycle)
        ):
            residual.add(leg.group)
        residual &= {x.group for x in positions.values()}
        return Journal(tuple(positions.values()), tickets, tuple(sorted(residual)))

    def checkpoint(self):
        raw = json.dumps(asdict(self), default=str, sort_keys=True, separators=(",", ":")).encode()
        require(len(raw) <= 2**20, "演练检查点过大，禁止丢弃回执后继续")
        return raw

    @classmethod
    def restore(cls, raw, digest):
        require(type(raw) is bytes and 0 < len(raw) <= 2**20, "演练检查点缺失或过大")
        trusted(raw, digest)

        def leg(d):
            return Leg(d["group"], d["symbol"], Decimal(d["units"]))

        try:
            obj = decode(raw)
            tickets = tuple(
                Ticket(
                    **{
                        **t,
                        "leg": leg(t["leg"]),
                        "lot": Decimal(t["lot"]),
                        "filled": Decimal(t["filled"]),
                    }
                )
                for t in obj["tickets"]
            )
            result = cls(tuple(map(leg, obj["positions"])), tickets, tuple(obj["residual"]))
            require(result.checkpoint() == raw, "检查点不规范")
            return result
        except (KeyError, ValueError, ArithmeticError, TypeError, RecursionError):
            raise Rejected("演练检查点无法还原") from None


@dataclass(frozen=True, slots=True)
class Change:
    leg: Leg
    price: Decimal
    reserve_usdt: Decimal
    cost_usdt: Decimal


@dataclass(frozen=True, slots=True)
class Review:
    action: str
    reason: str
    state: Journal
    protect: tuple[Leg, ...]
    handoff: tuple[Leg, ...]
    marked_usdt: tuple[tuple[str, Decimal], ...] = ()
    changes: tuple[Change, ...] = ()
    exit_symbols: tuple[str, ...] = ()

    @property
    def gross_usdt(self):
        # 有仓但缺标记价时必须保留未知，禁止报成零。
        if len(self.marked_usdt) != len(self.protect):
            return None
        with localcontext(_EXACT):
            return sum((v for _, v in self.marked_usdt), ZERO)


def review(
    state: Journal,
    intent: PairIntent | None,
    *,
    inventory: Inventory,
    limits: Limits,
    quotes: tuple[Quote, ...],
    now_ms: int,
    force_exit: frozenset[str] = frozenset(),
) -> Review:
    """离线验收单个目标组。返回的 state 仅是本次假设预留后的副本。

    force_exit 由独立风险层指定须优先移交的组。保护移交只列出现存腿，不假设
    已核实、已撤单或已经退出。任何实盘或模拟盘动作都不属于此接口。
    """
    require(
        type(state) is Journal
        and type(inventory) is Inventory
        and type(limits) is Limits
        and (intent is None or type(intent) is PairIntent)
        and _time(now_ms),
        "演练状态或时间缺失",
    )
    require(type(quotes) is tuple and all(type(q) is Quote for q in quotes), "报价格式异常")
    require(type(force_exit) is frozenset, "强制处理清单无效")
    for group in force_exit:
        _id(group)
    market = {q.symbol: q for q in quotes}
    require(len(market) == len(quotes), "同币报价重复")
    with localcontext(_EXACT):
        return _review(state, intent, inventory, limits, market, now_ms, force_exit)


def _review(state, intent, inv, limits, market, now, forced):
    held = _positions(inv.positions)
    journal = _positions(state.positions)
    # 账本与独立快照不一致时两边均不删除。冲突数量不用于估算可开额度。
    protected = tuple((journal | held).values()) if held != journal else inv.positions
    urgent = set(forced) | set(state.residual)
    pending = {t.key[:2] for t in state.pending}
    urgent.update(t.leg.group for t in state.tickets if t.filled and t.key[:2] in pending)
    if held != journal:
        urgent.update(p.group for p in protected)
    groups = {}
    for p in inv.positions:
        groups.setdefault(p.group, []).append(p)
    for group, pair in groups.items():
        if len(pair) != 2 or pair[0].units * pair[1].units >= 0:
            urgent.add(group)
    handoff = tuple(p for p in protected if p.group in urgent)
    marked = {
        s: abs(p.units) * market[s].face * market[s].mark
        for s, p in held.items()
        if s in market and held == journal and 0 <= now - market[s].at_ms <= limits.max_age_ms
    }

    def result(reason, action="PROTECT_ONLY", changes=(), after=state, *, transfer=False):
        return Review(
            action,
            reason,
            after,
            protected,
            protected if transfer else handoff,
            tuple(marked.items()),
            changes,
        )

    if not inv.isolated or not inv.reconciled or held != journal:
        return result("库存、隔离或独立对账未核清", transfer=True)
    if not 0 <= now - inv.at_ms <= limits.max_age_ms or any(
        t.ack_ms > inv.at_ms for t in state.tickets
    ):
        return result("库存过期、早于回执或时钟冲突", transfer=True)
    missing_protection = held != _positions(inv.protected)
    if state.pending:
        if missing_protection:
            return result("成交或撤单仍未决且保护不足，保留预留并移交", transfer=True)
        return result("成交或撤单仍未决，保留预留和保护")
    if missing_protection:
        return result("实际持仓保护不足或错配，移交核查", transfer=True)
    if urgent:
        return result("强制退出或残腿优先移交保护")
    if not inv.risk_known or intent is None or not inv.equity:
        return result("缺少风险、权益或配对依据")
    grid = Grid(limits.step_ms // 1000)
    if not grid.accepts(intent.target_ms) or grid.next(intent.target_ms) != intent.review_ms:
        return result("意图时格或复评间隔与宿主不符")
    if not intent.target_ms <= now < intent.expires_ms:
        return result("意图未到时或已到复评截止")
    group = intent.legs[0].group
    targets = {x.symbol: x for x in intent.legs}
    if any(
        t.target_ms >= intent.target_ms
        and (t.cycle == group or t.leg.group in (group, intent.replaces) or t.leg.symbol in targets)
        for t in state.tickets
    ):
        return result("本组本格已消费或已经过期")
    old = groups.get(intent.replaces or group, [])
    if intent.replaces and (not old or group in groups):
        return result("待替换的原组与实际库存不符")
    if any(s in held and held[s].group != (intent.replaces or group) for s in targets):
        return result("目标合约已归属其他配对")
    if old and not intent.replaces and set(targets) != {p.symbol for p in old}:
        return result("原组两腿不符，换组须先退出")
    if not old and not intent.legs[0].units:
        return result(intent.reason, "FLAT")
    # 先处理原组减量，绝不将尚未核清的减量抵扣新腿。
    closing = intent.replaces or any(p.units * targets[p.symbol].units < 0 for p in old)
    downs = {}
    for p in old:
        goal = ZERO if closing else targets[p.symbol].units
        if abs(goal) < abs(p.units):
            downs[p.symbol] = replace(p, units=goal - p.units)
    if downs:
        moves = downs
    else:
        moves = {
            s: replace(x, units=x.units - (held[s].units if s in held else ZERO))
            for s, x in targets.items()
        }
        if len(set(held) | set(targets)) > limits.seats:
            return result("超过已确认席位")

    needed = moves.keys() if downs else held.keys() | moves.keys()
    for symbol in needed:
        q = market.get(symbol)
        if q is None or not 0 <= now - q.at_ms <= limits.max_age_ms:
            return result("缺少可见且新鲜的报价")
        if symbol in held and held[symbol].units % q.lot:
            return result("实际库存与合约步长不符")
    if not moves.keys() <= inv.tradable:
        return result("涉及不可交易腿，原仓保留并移交保护", transfer=True)
    leg_cap = inv.equity * limits.leg_bps / 10000
    free = inv.equity * limits.gross_bps / 10000 - sum(marked.values(), ZERO)
    if not downs:
        if free < 0 or any(v > leg_cap for v in marked.values()):
            return result("原持仓超过组合或单腿上限", transfer=True)
        if not any(x.units for x in moves.values()):
            return result(intent.reason, "RETAIN")
        if old and not limits.allow_increase:
            return result("本轮未开放已有仓位增量")
        if not all(x.units for x in moves.values()):
            return result("不得单腿新增敞口")
    if any(x.units % market[s].lot for s, x in moves.items()):
        return result("目标张数不符合合约步长")

    # 指定的增减比例不能因逐币截断被改变。每份含整数个 lot，最多取公约数份。
    count = gcd(*(int(abs(x.units) / market[s].lot) for s, x in moves.items()))
    feasible = count
    per_leg = {}
    gross = cash = ZERO
    for s, x in moves.items():
        q = market[s]
        price, depth, reserve, cost = q.side(x.units)
        if price <= 0:
            return result("滑点后价格无有效档位")
        step = x.units / count
        feasible = min(feasible, int(depth // abs(step)))
        reserve *= abs(step)
        cost *= abs(step)
        if not downs:
            feasible = min(feasible, int(max(ZERO, leg_cap - marked.get(s, ZERO)) // reserve))
        gross += reserve
        # 1 倍现金情景。不利价差已经计入 cost，不能在买价里重复相加。
        cash += q.mark * q.face * abs(step) + cost
        per_leg[s] = (step, price, reserve, cost)
    if not downs:
        feasible = min(feasible, int(free // gross), int(inv.available // cash))
    if not feasible or any(abs(v[0]) * feasible < market[s].minimum for s, v in per_leg.items()):
        return result("共同可执行量不足，保留原仓和保护")
    changes = []
    tickets = list(state.tickets)
    for s, (step, price, reserve, cost) in per_leg.items():
        leg = replace(moves[s], units=step * feasible)
        changes.append(Change(leg, price, reserve * feasible, cost * feasible))
        tickets.append(Ticket(leg, market[s].lot, group, intent.target_ms, bool(downs), now))
    action = "REDUCE_ONLY" if downs else "INCREASE" if old else "OPEN"
    return result(intent.reason, action, tuple(changes), replace(state, tickets=tuple(tickets)))
