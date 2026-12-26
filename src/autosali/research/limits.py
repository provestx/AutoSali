"""三档名义上限和三种被动超限分支。方向相反不能抵扣。"""

from dataclasses import dataclass
from decimal import Decimal as D

from autosali.risk.portfolio import CAPS, Denied
from autosali.risk.sizing import floor_lot


@dataclass(frozen=True, slots=True)
class Holding:
    symbol: str
    quantity: D
    unit_value: D
    lot: D
    strength: D
    overlap: D


@dataclass(frozen=True, slots=True)
class Excess:
    ratio: D
    targets: dict[str, D]


def limits(group: str, equity: D, holdings: list[Holding], severe: D) -> Excess:
    if (
        group not in GROUPS
        or severe not in (D(".05"), D(".10"), D(".15"))
        or equity <= 0
        or len({h.symbol for h in holdings}) != len(holdings)
    ):
        raise Denied("超限配置、资产或持仓无效")
    if any(min(h.quantity, h.unit_value, h.lot) <= 0 or h.quantity % h.lot for h in holdings):
        raise Denied("持仓名义量或步长无效")
    single, total = [x * equity for x in CAPS[group[0]]]
    gross = sum((h.quantity * h.unit_value for h in holdings), D(0))
    max_ratio = max(
        [D(0), gross / total - 1, *[h.quantity * h.unit_value / single - 1 for h in holdings]]
    )
    targets = {}

    def reduce(ratio):
        return ratio > 0 and (group[1] == "1" or (group[1] == "2" and ratio >= severe))

    for h in holdings:
        value = h.quantity * h.unit_value
        if reduce(value / single - 1):
            target = floor_lot(single / h.unit_value, h.lot)
            targets[h.symbol] = target
            gross -= (h.quantity - target) * h.unit_value
    if reduce(gross / total - 1):
        for h in sorted(holdings, key=lambda p: (p.strength, -p.overlap, p.symbol)):
            if gross <= total:
                break
            prior = targets.get(h.symbol, h.quantity)
            target = floor_lot(prior - (gross - total) / h.unit_value, h.lot)
            gross -= (prior - target) * h.unit_value
            targets[h.symbol] = target
    return Excess(max_ratio, targets)


GROUPS = tuple(tier + str(n) for tier in CAPS for n in (1, 2, 3))
