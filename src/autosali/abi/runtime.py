"""宿主的单格授权。候选集合与并发席位互不替代，真实额度和回执仍由原组合账本处理。"""

from dataclasses import dataclass
from decimal import Decimal

from autosali.strategies.intent import Policy
from autosali.updates.payload import require

from .contracts import Capability, Intent, Portfolio, Prediction, symbols


@dataclass(frozen=True, slots=True)
class Snapshot:
    capability: Capability
    policy: Policy
    seats: int

    def __post_init__(self):
        require(self.policy.compatible, "策略核验失败")
        require(self.capability.grid.seconds in self.policy.horizons, "策略与模型周期不匹配")
        require(
            type(self.seats) is int and 1 <= self.seats <= min(self.policy.maxPositions, 5),
            "席位超出签名策略或宿主上限",
        )
        require(
            max(self.capability.first, self.policy.validFromMs)
            < min(self.capability.until, self.policy.validUntilMs),
            "模型与策略无共同有效期",
        )

    def valid(self, target):
        return (
            self.capability.grid.accepts(target)
            and self.capability.first <= target < self.capability.until
            and self.policy.validFromMs <= target < self.policy.validUntilMs
        )


@dataclass(frozen=True, slots=True)
class Decision:
    prediction: Prediction
    committed: int
    cost: Decimal
    intent: Intent


class Round:
    """同一时格的机会只消费一次。待核实和部分成交由宿主按全额占用传入。"""

    def __init__(self, snapshot, target, candidates):
        require(snapshot.valid(target), "模型或策略有效期、目标日历不符")
        self.snapshot = snapshot
        self.target = target
        self.candidates = frozenset(symbols(tuple(candidates), required=False))
        self.decisions = {}
        self.consumed = set()

    def register(self, symbol, prediction, committed, positions, cost, *, weak_windows=None):
        s = self.snapshot
        require(
            symbol in self.candidates and symbol not in self.decisions, "不在当期合格清单或回执重复"
        )
        prediction.check(s.capability, symbol, self.target)
        require(
            type(committed) is int and prediction.issued <= committed < self.target,
            "预测未按时落账，不补发",
        )
        portfolio = Portfolio(tuple(sorted(positions.items())), s.seats, cost)
        intent = s.policy.decide(prediction, portfolio, s.capability, weak_windows=weak_windows)
        self.decisions[symbol] = Decision(prediction, committed, cost, intent)
        return intent

    def ranked(self):
        rows = [
            (d.prediction, d.cost)
            for symbol, d in self.decisions.items()
            if symbol not in self.consumed and d.intent.action == "enter"
        ]
        return [p.symbol for p, _ in self.snapshot.policy.rank(rows)]

    def validate(self, symbol, intent, now, occupied, *, verified, scope):
        require(symbol in self.decisions and symbol not in self.consumed, "无对应预测或已消费")
        decision = self.decisions[symbol]
        require(decision.intent == intent and intent.symbol == symbol, "意图与原始记录不符")
        s = self.snapshot
        require(scope == s.capability.scope == decision.prediction.scope, "禁止跨用途消费预测")
        require(
            type(now) is int
            and self.target
            <= now
            < min(self.target + 60000, decision.prediction.expires, intent.review_at),
            "已过本格执行窗口",
        )
        require(verified is True, "账户、保护或组合风险未核实")
        if intent.action == "enter":
            require(symbol not in occupied and len(occupied) < s.seats, "原仓未清或席位不足")
        else:
            require(symbol in occupied and intent.action in ("exit", "hold"), "没有可管理的原仓")
        return intent

    def consume(self, symbol, intent, now, occupied, *, verified, scope):
        self.validate(symbol, intent, now, occupied, verified=verified, scope=scope)
        self.consumed.add(symbol)
        return intent
