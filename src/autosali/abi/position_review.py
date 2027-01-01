"""只读持仓复评。供宿主隔离验收，不注册执行权限或修改既有策略。"""

from dataclasses import dataclass, replace
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext

from ..strategies.explore_review import Review
from ..updates.payload import fields, require
from .contracts import symbols
from .forecast_group import REVIEW


def _positive(*numbers):
    require(all(type(n) is Decimal and n.is_finite() and n > 0 for n in numbers), "复评价格无效")


@dataclass(frozen=True, slots=True)
class Guard:
    side: int
    normal: Decimal
    backup: Decimal
    liquidation: Decimal
    buffer_bps: int

    def __post_init__(self):
        _positive(self.normal, self.backup, self.liquidation)
        require(
            type(self.side) is int
            and self.side in (-1, 1)
            and type(self.buffer_bps) is int
            and 200 <= self.buffer_bps < 10000
            and self.side * (self.normal - self.backup) > 0,
            "保护方向或余量无效",
        )

    def trigger(self, mark):
        _positive(mark)
        with localcontext() as ctx:
            ctx.prec = 80
            worst = min(mark, self.backup, key=lambda v: self.side * v)
            if self.side * (worst - self.liquidation) * 10000 <= mark * self.buffer_bps:
                return "buffer"
            if self.side * (mark - self.backup) <= 0:
                return "backup"
            if self.side * (mark - self.normal) <= 0:
                return "guard"
        return None


@dataclass(frozen=True, slots=True)
class Mode:
    normal_bps: int
    backup_bps: int
    buffer_bps: int

    @classmethod
    def negotiate(cls, requirements, protection, *, supported):
        fields(requirements, "fixedActiveExit", "independentProtection", "reviewSeconds", "actions")
        require(
            supported is True
            and requirements["fixedActiveExit"] is False
            and requirements["independentProtection"] is True
            and type(requirements["reviewSeconds"]) is int
            and requirements["reviewSeconds"] == REVIEW.seconds
            and requirements["actions"] == ["hold", "reduce", "exit"],
            "不支持此复评能力",
        )
        fields(protection, "normalBps", "backupBps", "minLiquidationBufferBps", "neverLoosen")
        require(protection["neverLoosen"] is True, "不可放宽持仓保护")
        return cls(
            protection["normalBps"], protection["backupBps"], protection["minLiquidationBufferBps"]
        )

    def __post_init__(self):
        require(
            all(type(v) is int for v in (self.normal_bps, self.backup_bps, self.buffer_bps))
            and 0 < self.normal_bps < self.backup_bps <= 200
            and 200 <= self.buffer_bps < 10000,
            "保护参数越界",
        )

    def levels(self, side, mark, tick, liquidation, *, prior=None):
        _positive(mark, tick, liquidation)
        require(type(side) is int and side in (-1, 1))
        with localcontext() as ctx:
            ctx.prec = 80

            def level(bps):
                raw = mark * (10000 - side * bps) / (10000 * tick)
                return (
                    raw.to_integral_value(rounding=ROUND_CEILING if side > 0 else ROUND_FLOOR)
                    * tick
                )

            normal, backup = level(self.normal_bps), level(self.backup_bps)
            if prior is not None:
                require(
                    type(prior) is Guard
                    and prior.side == side
                    and self.buffer_bps >= prior.buffer_bps
                    and side * (normal - prior.normal) >= 0
                    and side * (backup - prior.backup) >= 0,
                    "增持会放宽保护",
                )
                liquidation = max(liquidation, prior.liquidation, key=lambda x: side * x)
            guard = Guard(side, normal, backup, liquidation, self.buffer_bps)
            require(guard.trigger(mark) is None, "保护距离不足")
            return guard


@dataclass(frozen=True, slots=True)
class Binding:
    session: str
    strategy: str
    symbol: str
    position: str
    target: int
    lots: int

    def __post_init__(self):
        symbols((self.symbol,))
        require(
            all(type(s) is str and s for s in (self.session, self.strategy, self.position))
            and len(self.strategy) == 64
            and all(c in "0123456789abcdef" for c in self.strategy)
            and REVIEW.accepts(self.target)
            and type(self.lots) is int
            and self.lots > 0,
            "复评持仓标识无效",
        )


def action(payload):
    require(type(payload) is dict)
    kind = payload.get("action")
    if kind == "reduce":
        fields(payload, "action", "reduceLots")
        require(type(payload["reduceLots"]) is int and payload["reduceLots"] > 0, "减量手数无效")
    else:
        fields(payload, "action")
        require(kind in ("hold", "exit"), "不支持此复评动作")
    return kind


@dataclass(frozen=True, slots=True)
class Reduction:
    binding: Binding
    requested: int
    fills: tuple = ()
    settled: bool = False

    def __post_init__(self):
        require(
            type(self.requested) is int
            and 0 < self.requested <= self.binding.lots
            and type(self.settled) is bool
            and type(self.fills) is tuple
        )
        seen = set()
        for key, n in self.fills:
            require(type(key) is str and key and key not in seen and type(n) is int and n >= 0)
            seen.add(key)
        require(self.executed <= self.requested, "已确认成交超量")

    @property
    def executed(self):
        return sum(n for _, n in self.fills)

    @property
    def remaining(self):
        return self.binding.lots - self.executed

    @property
    def occupied(self):
        return not self.settled or self.remaining > 0

    def receipt(self, binding, key, lots):
        require(binding == self.binding and type(lots) is int and lots >= 0)
        require(type(key) is str and key)
        seen = dict(self.fills)
        if key in seen:
            require(seen[key] == lots, "成交回执冲突")
            return self
        require(not self.settled, "已核清的成交不可追加")
        return replace(self, fills=(*self.fills, (key, lots)))

    def reconcile(self, *, remaining, protected, terminal):
        require(
            terminal is True
            and type(remaining) is int
            and type(protected) is int
            and remaining == self.remaining == protected,
            "余仓与独立保护尚未核清",
        )
        return replace(self, settled=True)


@dataclass(frozen=True, slots=True)
class Decision:
    reason: str
    reduction: Reduction | None = None
    next_target: int | None = None
    streak: int | None = None


def decide(
    binding, guard, mark, *, now, covered, pending, expected, payload, until, review, signals
):
    """先保护，再核实在途及复评时效。仅返回核对结果，不能直接变成委托。"""
    require(type(guard) is Guard and type(binding) is Binding and type(pending) is bool)
    why = guard.trigger(mark)
    if why or covered is not True:
        return Decision(why or "unprotected")
    if pending:
        return Decision("wait")
    require(type(now) is int and type(until) is int and now < until, "复评授权已过期")
    if now < binding.target:
        return Decision("wait")
    require(
        expected == binding and now < binding.target + REVIEW.step and type(review) is Review,
        "复评目标或持仓不符",
    )
    kind = action(payload)
    keep, streak, _ = review.decide(**signals)
    if not keep or kind == "exit" or binding.target + REVIEW.step >= until:
        return Decision("exit", Reduction(binding, binding.lots))
    if kind == "reduce":
        n = payload["reduceLots"]
        require(n < binding.lots, "全部退出须明确选择退出")
        return Decision("reduce", Reduction(binding, n))
    return Decision("hold", next_target=binding.target + REVIEW.step, streak=streak)
