"""纯声明式策略。只输出目标及其理由，不能产生委托或取得交易器引用。"""

from dataclasses import asdict, dataclass
from decimal import Decimal

from autosali.abi.contracts import (
    ABI,
    INTENT,
    LIST,
    OPEN,
    PREDICTION,
    RISK,
    TRANSFER,
    Intent,
    Portfolio,
    Prediction,
    period,
    symbols,
    validity,
)

from .contract import encode, fields, matches, number, require, semver, sha

ENGINES = ("direction-mean.v1", "probability-mean.v1")


def weak_hold(support, signed, weak, net_gain):
    """仅缓冲轻微转弱。明确反向、第三次转弱或换向净增益为正时不续持。"""
    return (
        support >= Decimal(".48")
        and not (support == Decimal(".48") and signed < 0)
        and signed >= -2
        and type(weak) is int
        and 0 <= weak < 2
        and net_gain <= 0
    )


@dataclass(frozen=True, slots=True)
class Policy:
    id: str
    version: str
    minProtocol: str
    beforeProtocol: str
    engine: str
    universe: str
    symbols: tuple[str, ...]
    horizons: tuple[int, ...]
    horizonSeconds: int
    allowExtrapolation: bool
    rebalanceEvery: int
    validFromMs: int
    validUntilMs: int
    maxPositions: int
    targetBps: int
    floorBps: int
    comparisonBps: int
    coverCosts: bool
    longProbBps: int
    shortProbBps: int
    tailBps: int
    stopLossBps: int
    takeProfitBps: int
    schema: str = INTENT
    risk: str = RISK
    modelCapability: str = PREDICTION

    @classmethod
    def parse(cls, data):
        fields(data, *cls.__annotations__)
        rule = cls(**data)
        matches(rule.id, "[a-z][a-z0-9-]{0,39}")
        semver(rule.version)
        require(
            semver(rule.minProtocol) == semver(ABI) < semver(rule.beforeProtocol),
            "策略不接受本机 1.2.0 协议",
        )
        require(rule.schema == INTENT and rule.engine in ENGINES, "策略需要尚未审核的决策能力")
        require(rule.risk == RISK, "策略要求的风险或保护原语不可用")
        require(rule.modelCapability == PREDICTION, "策略所需预测协议不可用")
        validity(rule.validFromMs, rule.validUntilMs)
        require(
            type(rule.horizons) in (tuple, list)
            and 1 <= len(rule.horizons) <= 8
            and len({period(h) for h in rule.horizons}) == len(rule.horizons)
            and period(rule.horizonSeconds) in rule.horizons,
            "策略周期重复或缺少首选周期",
        )
        require(type(rule.allowExtrapolation) is type(rule.coverCosts) is bool, "策略标记类型错误")
        require(rule.universe in (OPEN, LIST), "策略候选池能力不支持")
        require(rule.universe != OPEN or not rule.symbols, "开放池不得附加固定币种名单")
        number(rule.maxPositions, 1, 5)
        number(rule.rebalanceEvery, 1, 24)
        number(rule.targetBps, 1, 10000)
        number(rule.floorBps, 0, 100)
        number(rule.tailBps, 1, 500)
        number(rule.longProbBps, 5000, 9900)
        number(rule.shortProbBps, 100, 5000)
        require(rule.shortProbBps <= 10000 - rule.longProbBps, "多空门槛超限")
        number(rule.comparisonBps, 10, 10)
        number(rule.stopLossBps, 1, 60)
        number(rule.takeProfitBps, 1, 120)
        return cls(
            **{
                **data,
                "symbols": symbols(rule.symbols, required=rule.universe == LIST),
                "horizons": tuple(rule.horizons),
            }
        )

    @property
    def compatible(self):
        return self == self.parse(asdict(self))

    @property
    def digest(self):
        return sha(encode(asdict(self)))

    def entry(self):
        from json import loads

        raw = encode(asdict(self))
        return {"rule": loads(raw), "digest": sha(raw), "bytes": len(raw)}

    def accepts(self, capability, symbol, target):
        route = capability.route(symbol, target)
        require(capability.grid.seconds in self.horizons, "策略与预测周期不兼容")
        require(self.universe == OPEN or symbol in self.symbols, "策略未声明该目标币")
        require(route != TRANSFER or self.allowExtrapolation, "策略未授权外推")
        require(self.validFromMs <= target < self.validUntilMs, "策略尚未生效或已过期")

    def decide(
        self, prediction: Prediction, portfolio: Portfolio, capability, *, weak_windows=None
    ):
        p = prediction
        p.check(capability, p.symbol, p.target)
        self.accepts(capability, p.symbol, p.target)
        require(portfolio.slots <= self.maxPositions, "确认席位超过策略上限")
        held = dict(portfolio.positions).get(p.symbol, 0)
        threshold = self.floorBps + (portfolio.cost_bps if self.coverCosts else 0)
        vote = p.score if self.engine == "direction-mean.v1" else p.probability
        up = p.up if self.engine == "direction-mean.v1" else p.probability >= 0.5
        wanted, reason = 0, "direction_or_cost"
        if (up and vote * 10000 >= self.longProbBps and p.mean > threshold) or (
            not up and vote * 10000 <= self.shortProbBps and p.mean < -threshold
        ):
            if (up and p.q05 < -self.tailBps) or (not up and p.q95 > self.tailBps):
                reason = "tail_risk"
            else:
                wanted = self.targetBps if up else -self.targetBps
                reason = "accepted"
        if held:
            # 同一格只续持或退出。反向信号不能反手，无同向加仓。
            # 仅在用户明确授权时由策略生成缓冲意图。不得把已登记的退出改写为续持。
            signed = p.mean if held > 0 else -p.mean
            support = p.probability if held > 0 else 1 - p.probability
            adverse = -p.q05 if held > 0 else p.q95
            buffered = (
                weak_windows is not None
                and held * wanted <= 0
                and reason != "tail_risk"
                and not self.coverCosts
                and adverse <= self.tailBps
                and weak_hold(support, signed, weak_windows, -2 * signed - portfolio.cost_bps)
            )
            if buffered:
                reason = "direction_or_cost"
            action = "hold" if held * wanted > 0 or buffered else "exit"
            wanted = held if action == "hold" else 0
        else:
            action = "enter" if wanted else "skip"
            if wanted and len(portfolio.positions) >= portfolio.slots:
                # 候补意图不占席。宿主必须先核实原仓退出和回执，过期自动作废。
                reason = "requires_vacancy"
        review = p.target
        for _ in range(self.rebalanceEvery):
            review = capability.grid.next(review)
        return Intent(
            self.id,
            self.version,
            self.digest,
            p.model,
            p.symbol,
            p.target,
            p.horizon,
            p.mode,
            action,
            wanted,
            min(
                review,
                p.target + self.rebalanceEvery * capability.grid.step,
                self.validUntilMs,
                capability.until,
            ),
            self.stopLossBps,
            self.takeProfitBps,
            self.risk,
            reason,
        )

    def recheck(self, prediction, current_cost):
        """最小张数复核后的实际盘口成本可否继续执行。"""
        return not self.coverCosts or abs(prediction.mean) > self.floorBps + current_cost

    def rank(self, candidates):
        """按扣成本后的边际收益排序。主机只负责给出报价和执行风险约束。"""
        return sorted(
            candidates, key=lambda item: (-(abs(item[0].mean) - item[1]), item[1], item[0].symbol)
        )
