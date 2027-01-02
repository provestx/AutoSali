"""候选合同的纯数据核对器。只计算单笔上限，不生成下单意图或授予执行权限。"""

from dataclasses import asdict, dataclass
from decimal import Decimal as D
from decimal import localcontext

from autosali.abi.forecast_group import REVIEW
from autosali.abi.pair_review import Inventory, Journal, Limits, Quote
from autosali.risk.portfolio import Exposure
from autosali.risk.sizing import (
    SINGLE_BACKUP,
    SINGLE_NORMAL,
    TOTAL_BACKUP,
    TOTAL_NORMAL,
    affordable_lots,
    floor_lot,
)
from autosali.strategies.contract import encode
from autosali.strategies.modules import valid_levels
from autosali.updates.payload import require, sha, trusted

VERSION = "portfolio.risk-budget.v1"
INVALID = "离线限额或风险证据不匹配"


def _amount(*values):
    require(
        all(
            type(v) is D
            and v.is_finite()
            and v >= 0
            and v.adjusted() < 24
            and v.as_tuple().exponent >= -24
            for v in values
        ),
        INVALID,
    )


@dataclass(frozen=True)
class Budget:
    limits: Limits
    levels: tuple[int, ...]
    entry_risk_bps: int
    deficit_bps: int


@dataclass(frozen=True)
class Capability:
    version: str
    role: str
    parent: str
    first: int
    until: int
    budget: Budget

    def digest(self):
        return sha(encode(asdict(self)))


@dataclass(frozen=True)
class Consent:
    model_pin: str
    strategy_pin: str
    target: int
    budget: Budget


@dataclass(frozen=True)
class Window:
    pin: str
    target: int
    budget: Budget


def negotiate(model: Capability, strategy: Capability, user: Consent, *, consent_pin, revoked):
    """只接受外部固定的双方摘要与显式预算。没有默认档位或旧合同回退。"""
    require(
        type(user) is Consent
        and type(user.target) is int
        and REVIEW.accepts(user.target)
        and type(revoked) is frozenset,
        INVALID,
    )
    for c, role, pin in (
        (model, "model", user.model_pin),
        (strategy, "strategy", user.strategy_pin),
    ):
        require(
            type(c) is Capability
            and c.version == VERSION
            and c.role == role
            and type(c.parent) is str
            and len(c.parent) == 64
            and all(x in "0123456789abcdef" for x in c.parent)
            and type(c.first) is type(c.until) is int
            and 0 < c.first <= user.target < user.target + REVIEW.step < c.until
            and type(pin) is str
            and pin not in revoked
            and c.parent not in revoked,
            INVALID,
        )
    budgets = (model.budget, strategy.budget, user.budget)
    for b in budgets:
        require(
            type(b) is Budget
            and type(b.limits) is Limits
            and not b.limits.allow_increase
            and b.limits.step_ms == REVIEW.step
            and type(b.levels) is tuple
            and valid_levels(list(b.levels))
            and type(b.entry_risk_bps) is type(b.deficit_bps) is int
            and 0 < b.entry_risk_bps <= 10000
            and 0 <= b.deficit_bps <= 10000,
            INVALID,
        )
    require(model.parent != strategy.parent, INVALID)
    trusted(encode(asdict(model)), user.model_pin)
    trusted(encode(asdict(strategy)), user.strategy_pin)
    levels = tuple(sorted(set.intersection(*(set(b.levels) for b in budgets))))
    require(levels, INVALID)
    limits = Limits(
        *(
            min(getattr(b.limits, k) for b in budgets)
            for k in ("seats", "leg_bps", "gross_bps", "max_age_ms")
        ),
        REVIEW.step,
    )
    budget = Budget(
        limits, levels, min(b.entry_risk_bps for b in budgets), min(b.deficit_bps for b in budgets)
    )
    trusted(encode(asdict(user)), consent_pin)
    require(consent_pin not in revoked, INVALID)
    return Window(consent_pin, user.target, budget)


@dataclass(frozen=True)
class Evidence:
    window_pin: str
    journal_pin: str
    target: int
    symbol: str
    side: int
    reference_bps: int
    symbol_bps: int
    requested: D
    edge_bps: D
    tail_bps: D
    volatility_bps: D
    correlation_factor: D
    normal_bps: D
    backup_bps: D


@dataclass(frozen=True)
class Snapshot:
    now: int
    account: Inventory
    quote: Quote
    existing: int
    cost_bps: D
    capacity: D
    held: tuple[tuple[str, Exposure], ...]


def _bound(w, e, journal, s, prior_cost):
    b = w.budget
    lim = b.limits
    require(
        type(s) is Snapshot and type(s.account) is Inventory and type(s.quote) is Quote, INVALID
    )
    inv, q = s.account, s.quote
    require(
        type(s.now) is int
        and w.target <= q.at_ms <= s.now < w.target + REVIEW.step
        and w.target <= inv.at_ms <= s.now
        and s.now - min(q.at_ms, inv.at_ms) < lim.max_age_ms
        and q.symbol == e.symbol
        and q.symbol in inv.tradable
        and type(s.existing) is int
        and s.existing in b.levels
        and inv.reconciled
        and inv.isolated
        and inv.risk_known
        and inv.equity > 0
        and inv.positions == inv.protected == journal.positions
        and len(inv.positions) < lim.seats
        and type(s.held) is tuple
        and tuple(k for k, _ in s.held) == tuple(x.symbol for x in inv.positions)
        and all(k != q.symbol and type(v) is Exposure for k, v in s.held),
        INVALID,
    )
    _amount(s.cost_bps, s.capacity)
    eq = inv.equity
    held = Exposure()
    for _, v in s.held:
        _amount(v.normal, v.backup, v.notional, v.margin)
        require(
            min(v.normal, v.backup, v.notional, v.margin) > 0
            and v.normal <= eq * SINGLE_NORMAL
            and v.backup <= eq * SINGLE_BACKUP,
            INVALID,
        )
        held += v
    _, depth, unit, fee = q.side(e.side)
    cost = max(s.cost_bps, prior_cost)
    require(s.cost_bps * unit >= fee * 10000, INVALID)
    loss = max(e.tail_bps, e.volatility_bps) * e.correlation_factor + max(D(0), cost - e.edge_bps)
    require(loss > 0, INVALID)
    if cost - e.edge_bps > b.deficit_bps:
        return D(0), unit
    room = min(
        eq * min(lim.leg_bps, e.symbol_bps) / 10000,
        eq * lim.gross_bps / 10000 - held.notional,
        s.capacity,
        inv.available,
    )
    if room <= 0 or held.normal >= eq * TOTAL_NORMAL or held.backup >= eq * TOTAL_BACKUP:
        return D(0), unit
    # 只取交集。参考份额用于解释策略风险，不把它当单币额度或保证金。
    qty = min(
        floor_lot(min(e.requested, depth, q.bid_units, q.ask_units), q.lot),
        affordable_lots(room, unit, q.lot),
        affordable_lots(eq * b.entry_risk_bps, unit * loss, q.lot),
    )
    for rate, own, total, used in (
        (e.normal_bps, SINGLE_NORMAL, TOTAL_NORMAL, held.normal),
        (e.backup_bps, SINGLE_BACKUP, TOTAL_BACKUP, held.backup),
    ):
        qty = min(
            qty, affordable_lots(10000 * min(eq * own, eq * total - used), unit * rate, q.lot)
        )
    return (qty if qty >= q.minimum else D(0)), unit


def plan_digest(e, initial):
    """冻结风险输入和首报价。第二次定价必须使用独立保存的首次摘要。"""

    def data(x):
        if type(x) is D:
            return str(x)
        if type(x) is frozenset:
            return sorted(x)
        if type(x) is dict:
            return {k: data(v) for k, v in x.items()}
        if type(x) is tuple:
            return [data(v) for v in x]
        return x

    return sha(encode(data((asdict(e), asdict(initial)))))


def ceiling(
    model,
    strategy,
    user,
    journal: Journal,
    e: Evidence,
    initial: Snapshot,
    *,
    consent_pin,
    revoked,
    plan_pin,
    reprice=None,
):
    """每次从冻结数据重算。未决、残仓与未知状态拒绝，最小手超限返回零。"""
    w = negotiate(model, strategy, user, consent_pin=consent_pin, revoked=revoked)
    require(
        type(journal) is Journal
        and type(e) is Evidence
        and type(initial) is Snapshot
        and type(plan_pin) is str
        and plan_pin not in revoked
        and plan_pin == plan_digest(e, initial)
        and not journal.pending
        and not journal.residual
        and e.window_pin == w.pin
        and e.journal_pin == sha(journal.checkpoint())
        and type(e.target) is int
        and e.target == w.target
        and type(e.side) is int
        and e.side in (-1, 1)
        and type(e.reference_bps) is type(e.symbol_bps) is int
        and 0 < e.reference_bps <= 10000
        and 0 < e.symbol_bps <= 10000,
        INVALID,
    )
    _amount(
        e.requested,
        e.edge_bps,
        e.tail_bps,
        e.volatility_bps,
        e.correlation_factor,
        e.normal_bps,
        e.backup_bps,
    )
    require(
        e.requested > 0
        and max(e.tail_bps, e.volatility_bps) > 0
        and e.correlation_factor >= 1
        and 0 < e.normal_bps <= e.backup_bps <= 10000,
        INVALID,
    )
    with localcontext() as ctx:
        ctx.prec = 192
        size, unit = _bound(w, e, journal, initial, D(0))
        if reprice is None:
            return size
        updated, latest = _bound(w, e, journal, reprice, initial.cost_bps)
        a, z = initial.quote, reprice.quote
        require(
            initial.existing == reprice.existing
            and initial.now <= reprice.now
            and a.at_ms <= z.at_ms
            and initial.account.at_ms <= reprice.account.at_ms
            and (a.face, a.lot, a.minimum, a.tick) == (z.face, z.lot, z.minimum, z.tick),
            INVALID,
        )
        cap = min(size, updated, affordable_lots(size * unit, latest, z.lot))
        return cap if cap >= z.minimum else D(0)
