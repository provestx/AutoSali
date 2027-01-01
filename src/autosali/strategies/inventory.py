"""按已成交逐仓保证金决定是否补仓。只消费冻结行情，不读取账户或发送请求。"""

from dataclasses import dataclass
from decimal import Decimal as D
from itertools import pairwise
from math import fsum, isfinite, log

from ..updates.payload import fields, require


@dataclass(frozen=True)
class InventoryRule:
    maintainBps: int
    participationBps: int
    stopBps: int
    takeBps: int
    normalSlipBps: int
    urgentSlipBps: int

    @classmethod
    def parse(cls, row):
        fields(row, *cls.__annotations__)
        require(all(type(v) is int for v in row.values()))
        v = cls(**row)
        require(
            1 <= v.maintainBps <= 10000
            and 1 <= v.participationBps <= 100
            and 1 <= v.stopBps <= 60
            and 1 <= v.takeBps <= 120
            and 0 <= v.normalSlipBps <= v.urgentSlipBps <= 100
        )
        return v

    def market(self, tape, q):
        require(
            len(tape) == 61 and all(row[6] == 1 and row[3] > 0 and isfinite(row[3]) for row in tape)
        )
        rv = fsum((10000 * (log(b[3]) - log(a[3]))) ** 2 for a, b in pairwise(tape))
        friction = (10 + self.normalSlipBps + self.urgentSlipBps + 20000 * q.tick / q.mark) * (
            1 + D(str(rv)) / self.stopBps**2
        )
        volume = D(str(tape[-1][4]))
        require(volume.is_finite() and volume > 0)
        return friction, volume * self.participationBps / 10000


@dataclass(frozen=True)
class Opportunity:
    symbol: str
    held: bool
    capacity: D
    friction: D
    net: D
    unit: D
    minimum: D
    room: D

    def rank(self):
        return not self.held, -self.capacity / self.friction, -self.net, self.symbol


def allocate(options, left, vacancies):
    """按排名先给最小合法量，再均分剩余，第二轮分配未用额度。"""
    plan = {}
    for x in sorted(options, key=Opportunity.rank):
        if not x.held and vacancies <= 0:
            continue
        if x.minimum > min(x.room, left):
            continue
        plan[x] = x.minimum
        left -= x.minimum
        vacancies -= int(not x.held)
    if plan:
        share = left / len(plan)
        for first in (True, False):
            for x, value in plan.items():
                amount = min(x.room - value, left, share if first else left) // x.unit * x.unit
                plan[x] += amount
                left -= amount
    return {x.symbol: v for x, v in plan.items()}
