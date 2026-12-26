"""按可得时点维护名单。当前周期读取上次快照，本次换入只影响之后的决策。"""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from statistics import median

from .market import DAY, HOUR
from .models import Candle
from .okx.wire import Rejected, check_symbol


@dataclass(frozen=True, slots=True)
class Liquidity:
    symbol: str
    observed_ms: int
    turnover: Decimal
    spread: Decimal
    depth: Decimal
    completeness: Decimal

    def __post_init__(self):
        check_symbol(self.symbol)
        if (
            not all(
                isinstance(n, Decimal) and n.is_finite() and n > 0
                for n in (self.turnover, self.spread, self.depth, self.completeness)
            )
            or self.completeness > 1
        ):
            raise Rejected("流动性指标缺失或无效")


def turnover7(rows: list[Candle], end: int) -> Decimal:
    if end % HOUR or len(rows) != 168:
        raise Rejected("过去 7 日小时数不足")
    start = end - 7 * DAY
    for i, c in enumerate(rows):
        if (
            not c.confirmed
            or c.interval_ms != HOUR
            or c.start_ms != start + i * HOUR
            or c.symbol != rows[0].symbol
            or not c.quote_volume.is_finite()
            or c.quote_volume < 0
        ):
            raise Rejected("小时线缺失、错配或尚未收盘")
    return median([sum(c.quote_volume for c in rows[i : i + 24]) for i in range(0, 168, 24)])


def liquidity_order(observations: list[Liquidity], at_ms: int) -> list[str]:
    """研究基线，各项使用等权截面中秩，不按张数或不同面值直接相加。"""
    if len({o.symbol for o in observations}) != len(observations) or any(
        not 0 < o.observed_ms <= at_ms for o in observations
    ):
        raise Rejected("流动性快照重复或使用了未来数据")
    ranks = defaultdict(int)
    for feature in ("turnover", "spread", "depth", "completeness"):
        values = defaultdict(list)
        for o in observations:
            values[getattr(o, feature)].append(o.symbol)
        count = 0
        for key in sorted(values, reverse=feature != "spread"):
            for name in values[key]:
                ranks[name] += 2 * count + len(values[key]) - 1
            count += len(values[key])
    spreads = {o.symbol: o.spread for o in observations}
    return sorted(ranks, key=lambda s: (ranks[s], spreads[s], s))


@dataclass(frozen=True, slots=True)
class Pool:
    effective_after: int
    members: tuple[str, ...]
    waiting: tuple[str, ...] = ()

    def __post_init__(self):
        if len(self.members) > 30 or len(set(self.members)) != len(self.members):
            raise Rejected("名单超过 30 或重复")
        for symbol in self.members + self.waiting:
            check_symbol(symbol)

    def refresh(
        self,
        at_ms: int,
        observations: list[Liquidity],
        *,
        confirmations: int,
        immediate: frozenset[str] = frozenset(),
    ) -> "Pool":
        if confirmations not in (1, 2) or at_ms <= self.effective_after:
            raise Rejected("换池时间或候补确认期数无效")
        ranked = [s for s in liquidity_order(observations, at_ms) if s not in immediate]
        return self.refresh_ranked(at_ms, ranked, confirmations=confirmations)

    def refresh_ranked(self, at_ms: int, ranked: list[str], *, confirmations: int) -> "Pool":
        if (
            confirmations not in (1, 2)
            or at_ms <= self.effective_after
            or len(ranked) != len(set(ranked))
        ):
            raise Rejected("名单重复或换池周期不符")
        top = ranked[:30]
        prior = set(self.members)
        # 建池只用第一份合格名单，之后候补须连续达标。缺少数据的老成员不得填空。
        waiting = (
            tuple(s for s in top if s not in prior and s not in self.waiting)
            if (self.effective_after > 0 and confirmations == 2)
            else ()
        )
        new = [s for s in top if s not in waiting]
        keep = [s for s in ranked if s in prior and s not in new]
        return Pool(at_ms, tuple((new + keep)[:30]), waiting)

    def disable(self, banned: set[str]) -> "Pool":
        return Pool(
            self.effective_after,
            tuple(s for s in self.members if s not in banned),
            tuple(s for s in self.waiting if s not in banned),
        )
