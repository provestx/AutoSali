"""仅离线。复用已协商的常规授权窗口，输出建议，不导入账户、下单或设置接口。"""

from dataclasses import dataclass
from decimal import Decimal as D

from .explore import Window, valid_levels
from .forecast_group import REVIEW


@dataclass(frozen=True)
class Scenario:
    target: int
    direction: int
    actual: int
    user_max: int
    notional_bps: D
    remaining_bps: D
    depth_bps: D
    margin_budget_bps: D
    volatility_bps: D
    cost_bps: D
    mean_bps: D
    risk_budget_bps: D
    # 各档备用保护价到强平价的不利方向距离，按标记价折算基点。
    buffers: dict[int, D]


@dataclass(frozen=True)
class Advice:
    target: int
    direction: int
    notional_bps: D
    actual: int
    suggested: int | None
    reason: str

    @property
    def differs(self):
        return self.suggested is not None and self.actual != self.suggested


def advise(window: Window, x: Scenario) -> Advice:
    """名义预算和建议保证金预算均为权益基点。已持有和未决预占须先从剩余额度中扣除。"""

    def result(level, reason):
        return Advice(x.target, x.direction, x.notional_bps, x.actual, level, reason)

    if not (
        type(window) is Window
        and window.module.fixed
        and window.review is not None
        and type(x.target) is int
        and REVIEW.accepts(x.target)
        and window.target <= x.target
        and REVIEW.next(x.target) < window.until
        and valid_levels(list(window.levels))
        and type(x.user_max) is int
        and 1 <= x.user_max <= 3
        and type(x.actual) is int
        and 1 <= x.actual <= 10
        and type(x.direction) is int
        and x.direction in (-1, 1)
    ):
        return result(None, "授权、评估时点或逐仓档位无效")
    amounts = (
        x.notional_bps,
        x.remaining_bps,
        x.depth_bps,
        x.margin_budget_bps,
        x.volatility_bps,
        x.cost_bps,
        x.risk_budget_bps,
    )
    if not (
        all(type(v) is D and v.is_finite() and 0 <= v <= 10000 for v in amounts)
        and type(x.mean_bps) is D
        and x.mean_bps.is_finite()
        and abs(x.mean_bps) <= 10000
        and type(x.buffers) is dict
        and all(type(k) is int and 1 <= k <= 3 for k in x.buffers)
    ):
        return result(None, "风险数据不全")
    if x.direction * x.mean_bps <= 0 or abs(x.mean_bps) - x.cost_bps < -min(window.loss_bps, 60):
        return result(None, "方向或扣费后收益不符")
    if (
        not 0
        < x.notional_bps
        <= min(
            80,
            window.module.rule.targetBps,
            window.review.perSymbolBps,
            window.gross_bps,
            x.remaining_bps,
            x.depth_bps,
        )
    ):
        return result(None, "目标超过名义预算或可成交深度")
    # 不以高倍减小名义损失。压力位至少覆盖两倍波动及 2% 备用保护距离。
    shock = max(D(200), 2 * x.volatility_bps) + x.cost_bps
    if x.notional_bps * shock > min(x.risk_budget_bps, D(100)) * 10000:
        return result(None, "压力损失超过剩余风险预算")
    for level in window.levels:
        if level > x.user_max:
            break
        gap = x.buffers.get(level)
        if type(gap) is not D or not gap.is_finite() or gap < shock:
            continue
        # 在独立的建议保证金上限内选择最低档。保留费用，不把倍数乘到名义金额。
        if x.notional_bps * (10000 + level * x.cost_bps) <= x.margin_budget_bps * level * 10000:
            return result(
                level,
                "满足保证金预算与强平缓冲的最低档"
                if level == x.actual
                else "建议档位与账户不同，仅供离线比较",
            )
    return result(None, "授权范围内没有满足保证金和强平缓冲的档位")
