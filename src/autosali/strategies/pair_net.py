"""逐格配对候选。只读宿主的预测、补充量和已对账库存，返回目标及独立增量估值。"""

import re
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from decimal import ROUND_CEILING, ROUND_FLOOR, Context, Decimal, localcontext
from types import MappingProxyType

from autosali.abi.compatibility import PAIR_NET, group_policy, validate
from autosali.abi.contracts import OPEN
from autosali.abi.forecast_group import REVIEW, ForecastGroup
from autosali.abi.pair_cycle import Frame, Valuation
from autosali.abi.pair_inputs import CONTRACT, valid
from autosali.abi.pair_review import Journal, Leg, PairIntent, review
from autosali.updates.payload import require, sha

from .contract import encode
from .intent import BUFFER, IMPACT

D = Decimal
BPS = D(10000)
UNIT = D("1e-24")


# 仅在宿主实际决策期间收集匿名计数。复核报价、重新估值和并发会话互不累计。
_screen = ContextVar("pair_screen", default=None)


@contextmanager
def screening():
    counts = Counter()
    token = _screen.set(counts)
    try:
        yield counts
    finally:
        _screen.reset(token)


@dataclass(frozen=True)
class _Signal:
    side: int
    mean: D
    value: D
    memory: D
    capacity: D
    risk: D
    hedge: bool
    rejected: str = ""


def _signal(head, row, policy):
    p = head.probability * BPS
    long = p >= policy.longProbBps and head.mean_bps > policy.floorBps
    short = p < 5000 and p <= policy.shortProbBps and head.mean_bps < -policy.floorBps
    side = 1 if long else -1 if short else 0
    tail = max(D(0), -head.q05_bps if long else head.q95_bps)
    rejected = "" if side else "方向概率或预期收益未达标"
    if tail > policy.tailBps:
        if side:
            rejected = "尾部风险超限"
        side = 0
    cap = min(row[k] for k in ("c31_usdt", "capacity_q10_usdt_0", "capacity_q10_usdt_5", "q15"))
    return _Signal(
        side,
        head.mean_bps,
        D(str(row["value_bp"])),
        D(str(row["memory_bp"])),
        D(str(cap)),
        tail * D(str(max(row["exit_risk"], row["tail_any"]))),
        row["hedge"],
        rejected,
    )


class PairNet:
    """每格重建，additional_bps 是逐币已核资金费及剩余风险成本上界，不含盘口费用。"""

    trading_authority = False

    def __init__(
        self, strategy, *, selection, journal, auxiliary, auxiliary_sha256, additional_bps
    ):
        require(
            validate(strategy)["kind"] == "strategy"
            and PAIR_NET in strategy["requires"]
            and type(selection) is tuple
            and len(selection) == 4
            and all(type(d) is str and re.fullmatch("[0-9a-f]{64}", d) for d in selection)
            and selection[3] == sha(encode(strategy)),
            "未核实配对能力或本次选择",
        )
        self.policy = group_policy(strategy["spec"])
        require(
            self.policy.universe == OPEN
            and self.policy.allowExtrapolation
            and type(journal) is Journal
            and not journal.pending
            and not journal.residual
            and type(auxiliary) is tuple
            and type(additional_bps) is dict,
            "缺少全池授权、无在途库存或额外成本",
        )
        self.journal = journal
        self.checkpoint = sha(journal.checkpoint())
        self.selection = selection
        self.scope = strategy["scope"]
        self.rows = tuple(MappingProxyType(dict(row)) for row in auxiliary)
        self.digest = auxiliary_sha256
        self.extra = MappingProxyType(additional_bps.copy())

    def _signals(self, f, counts=None):
        t, inv, limits = f.target_ms, f.inventory, f.limits
        require(
            type(f) is Frame
            and f.groups
            and self.policy.validFromMs <= t <= f.now_ms < self.policy.validUntilMs
            and limits.step_ms == REVIEW.step
            and not limits.allow_increase
            and limits.seats <= self.policy.maxPositions
            and inv.isolated
            and inv.reconciled
            and inv.risk_known
            and inv.equity
            and 0 <= f.now_ms - inv.at_ms <= limits.max_age_ms
            and set(inv.positions) == set(inv.protected) == set(self.journal.positions),
            "配对时格、库存或保护未核清",
        )
        first = f.groups[0]
        context = [self.selection, first.receipt.input_sha256, t, self.checkpoint]
        fields = {k: v for spec in CONTRACT.values() for k, v in spec.items()}
        require(
            sha(encode([context, fields, [sorted(r.items()) for r in self.rows]])) == self.digest
            and len(self.rows) == len(f.groups),
            "补充估值与组合、输入、时格或库存不符",
        )
        out = {}
        last = ""
        for group, row in zip(f.groups, self.rows, strict=True):
            name = group.receipt.symbol
            require(
                type(group) is ForecastGroup
                and group.spec == first.spec
                and group.spec.source_scope == self.scope
                and group.receipt.input_sha256 == first.receipt.input_sha256
                and row.keys() == fields.keys() | {"symbol"}
                and last < name == row["symbol"]
                and all(valid(row[k], unit) for k, unit in fields.items()),
                "名单、补充估值或预测错位",
            )
            last = name
            heads = group.require_current(
                target_ms=t, now_ms=f.now_ms, uncertainty_ms=group.receipt.uncertainty_ms
            )
            cost = self.extra.get(name)
            if (
                row["exit_risk"] is not None
                and type(cost) is D
                and cost.is_finite()
                and 0 <= cost < BPS
                and cost.as_tuple().exponent >= -24
            ):
                out[name] = _signal(heads[0], row, self.policy)
            elif counts is not None:
                reason = "退出风险未知" if row["exit_risk"] is None else "附加成本无效"
                counts["合约·" + reason] += 1
        require(
            out and all(p.symbol in out for p in inv.positions), "风险或附加成本未知，仅保留保护"
        )
        return out

    def _value(self, f, changes, signals, market, counts=None):
        # 新组与原库存不重叠，旧组不动时其未来现金流在增量中相消。
        forecast = relative = extra = net = D(0)
        for c in changes:
            symbol, units = c.leg.symbol, c.leg.units
            q, signal = market[symbol], signals[symbol]
            signed = q.mark * q.face * units
            amount = abs(signed)
            forecast += signed * signal.mean / BPS
            # value_bp 为做空方向价值。两种估计取较保守者，不相加。
            relative -= signed * signal.value / BPS
            net += signed
            exit_price, exit_depth, _, exit_cost = q.side(-units)
            if exit_price <= 0 or abs(units) > exit_depth:
                if counts is not None:
                    counts["组合·退出深度不足"] += 1
                return None
            # 实际进场费用由 priced 计一次。预留反向退出，整回合不低于比较费用与冲击下界。
            spread = (q.ask - q.bid) / q.mark * BPS
            floor = max(self.policy.comparisonBps, 2 * q.fee_bps) + spread + 2 * IMPACT
            remaining = max(exit_cost * abs(units), amount * floor / BPS - c.cost_usdt)
            remaining += (
                amount * (self.extra[symbol] + signal.risk + BUFFER + self.policy.floorBps) / BPS
            )
            if signed * signal.mean / BPS <= remaining + c.cost_usdt:
                if counts is not None:
                    counts["组合·单边收益不足以覆盖成本"] += 1
                return None
            extra += remaining
        # 不把张数取整残留当作中性，按残余名义全额计提。
        return Valuation(
            f.target_ms,
            f.groups[0].receipt.input_sha256,
            self.checkpoint,
            changes,
            min(forecast, relative).quantize(UNIT, rounding=ROUND_FLOOR),
            (extra + abs(net)).quantize(UNIT, rounding=ROUND_CEILING),
        )

    def _plan(self, f, counts=None):
        if counts is None:
            counts = Counter()
        counts["合约总数"] = len(f.groups)
        signals = self._signals(f, counts)
        t, inv, limits = f.target_ms, f.inventory, f.limits
        market = {q.symbol: q for q in f.quotes if 0 <= f.now_ms - q.at_ms <= limits.max_age_ms}
        require(len({q.symbol for q in f.quotes}) == len(f.quotes), "报价重复")
        expires = min(self.policy.validUntilMs, f.groups[0].expires_ms)
        held = {}
        for leg in inv.positions:
            require(leg.symbol in market and leg.symbol in inv.tradable, "原仓缺少报价或不可交易")
            held.setdefault(leg.group, []).append(leg)
        intents = []
        reducing = False
        for name in sorted(held):
            legs = tuple(held[name])
            require(len(legs) == 2 and legs[0].units * legs[1].units < 0, "持仓残腿须移交保护")
            keep = True
            value = D(0)
            for leg in legs:
                q, sig = market[leg.symbol], signals[leg.symbol]
                marked = leg.units * q.face * q.mark
                # 本格只复核继续持有的额外收益，已付开仓成本不再扣一次。
                edge = max(sig.value, sig.memory) if marked < 0 else sig.value
                ongoing = self.extra[leg.symbol] + sig.risk
                value -= marked * edge + abs(marked) * ongoing
                keep &= marked * sig.side > 0 and abs(sig.mean) > ongoing + self.policy.floorBps
            keep = keep and value > 0
            if not keep:
                reducing = True
                legs = tuple(replace(p, units=D(0)) for p in legs)
            intents.append(
                PairIntent(
                    legs,
                    t,
                    t + REVIEW.step,
                    expires,
                    "逐格续持" if keep else "配对优势消失，先减仓",
                )
            )
        if reducing or len(inv.positions) + 2 > limits.seats:
            counts["先减仓" if reducing else "剩余席位不足"] += 1
            return tuple(intents), None
        occupied = {p.symbol for p in inv.positions}
        eligible = sorted((signals.keys() & market.keys() & inv.tradable) - occupied)
        for name in signals:
            if name not in market:
                reason = "无有效报价"
            elif name not in inv.tradable:
                reason = "不可交易"
            elif name in occupied:
                reason = "已有持仓"
            elif signals[name].rejected:
                reason = signals[name].rejected
            elif (signals[name].side == 1) != signals[name].hedge:
                reason = "方向与对冲要求不符"
            else:
                continue
            counts["合约·" + reason] += 1
        if not held:
            expected = {g.receipt.symbol for g in f.groups} & inv.tradable
            require(
                len(eligible) >= 2 or expected <= set(eligible),
                "缺同格费用、风险或报价，仅保留保护",
            )
        longs = [s for s in eligible if signals[s].side == 1 and signals[s].hedge]
        shorts = [s for s in eligible if signals[s].side == -1 and not signals[s].hedge]
        counts["可做多"] = len(longs)
        counts["可做空"] = len(shorts)
        counts["组合总数"] = len(longs) * len(shorts)
        budget = min(
            inv.equity * min(self.policy.targetBps, limits.leg_bps) / BPS, inv.available / 2
        )
        best, picked, valuation = D(0), None, None
        for a in longs:
            for b in shorts:
                group = sha(encode([t, a, b]))
                common = min(budget, signals[a].capacity, signals[b].capacity)
                for symbol, side in ((a, 1), (b, -1)):
                    q = market[symbol]
                    common = min(common, q.mark * q.face * min(q.side(side)[1], q.side(-side)[1]))
                legs = []
                # 先按较粗步长定共同名义，再向下取整另一腿。容量预测不能替代可见深度。
                for symbol in sorted(
                    (a, b),
                    key=lambda s: market[s].lot * market[s].face * market[s].mark,
                    reverse=True,
                ):
                    q = market[symbol]
                    size = (common // (q.mark * q.face * q.lot)) * q.lot
                    if size < q.minimum:
                        break
                    common = size * q.mark * q.face
                    legs.append(Leg(group, symbol, size if symbol == a else -size))
                if len(legs) != 2:
                    counts["组合·取整后不足最小数量"] += 1
                    continue
                intent = PairIntent(tuple(legs), t, t + REVIEW.step, expires, "新增配对净优势为正")
                preview = review(
                    self.journal,
                    intent,
                    inventory=inv,
                    limits=limits,
                    quotes=f.quotes,
                    now_ms=f.now_ms,
                )
                if preview.action != "OPEN":
                    counts["组合·" + preview.reason] += 1
                    continue
                amount = self._value(f, preview.changes, signals, market, counts)
                if amount is None:
                    continue
                net = (
                    amount.advantage_usdt
                    - amount.additional_cost_usdt
                    - sum(c.cost_usdt for c in preview.changes)
                )
                counts["净收益为正" if net > 0 else "组合·净收益不为正"] += 1
                if net > best:
                    best, valuation = net, amount
                    picked = replace(intent, legs=tuple(c.leg for c in preview.changes))
        if picked:
            intents.append(picked)
        return tuple(intents), valuation

    def __call__(self, frame):
        with localcontext(Context(prec=192)):
            return self._plan(frame, _screen.get())[0]

    def value_change(self, frame, checkpoint, changes):
        require(checkpoint == self.checkpoint, "库存锚点已改变")
        with localcontext(Context(prec=192)):
            _, value = self._plan(frame)
        require(value is not None and value.changes == changes, "本次可执行量或估值已变化")
        return value
