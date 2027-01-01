"""可选数据策略。输入为本格已核实的独立信号及成本，不访问账户，不产生开仓授权。"""

from dataclasses import dataclass
from decimal import Decimal as D

from ..updates.payload import fields, require


@dataclass(frozen=True)
class Review:
    sameMeanKeepsPosition: bool
    oppositeConfirmations: int
    reverseNetBps: int
    replacementNetBps: int
    perSymbolBps: int
    weakSignalMayAdd: bool

    @classmethod
    def parse(cls, row):
        fields(
            row,
            "sameMeanKeepsPosition",
            "oppositeConfirmations",
            "reverseNetBps",
            "replacementNetBps",
            "perSymbolBps",
            "weakSignalMayAdd",
        )
        rule = cls(**row)
        require(
            type(rule.sameMeanKeepsPosition) is bool
            and rule.weakSignalMayAdd is False
            and all(
                type(n) is int
                for n in (
                    rule.oppositeConfirmations,
                    rule.reverseNetBps,
                    rule.replacementNetBps,
                    rule.perSymbolBps,
                )
            )
            and 1 <= rule.oppositeConfirmations <= 10
            and 1 <= rule.perSymbolBps <= 2500
            and 0 <= rule.reverseNetBps <= 10000
            and 0 <= rule.replacementNetBps <= 10000,
            "探索复评参数不兼容",
        )
        return rule

    def decide(self, *, aligned, streak, strong, reverse_net, alternative_net, exit_cost):
        require(
            type(streak) is int
            and streak >= 0
            and type(strong) is bool
            and all(type(n) is D and n.is_finite() for n in (aligned, reverse_net, exit_cost))
            and exit_cost >= 0
            and (
                alternative_net is None
                or type(alternative_net) is D
                and alternative_net.is_finite()
            )
        )
        if aligned > 0:
            return (self.sameMeanKeepsPosition or strong), 0, "same" if strong else "weak"
        if aligned == 0:
            return False, 0, "neutral"
        count = streak + 1
        if strong and reverse_net > self.reverseNetBps:
            return False, count, "reverse-net"
        if (
            alternative_net is not None
            and alternative_net - aligned > exit_cost + self.replacementNetBps
        ):
            return False, count, "replacement-net"
        if count >= self.oppositeConfirmations:
            return False, count, "confirmed"
        return True, count, "waiting"
