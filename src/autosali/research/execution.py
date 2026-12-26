"""离线撮合代理。只用交易前最后一根成交量限制参与度，不推断真实排队。"""

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR
from decimal import Decimal as D

from autosali.models import Side
from autosali.risk.portfolio import Denied, StudyLimits, Terms
from autosali.risk.sizing import floor_lot

from .limits import GROUPS


@dataclass(frozen=True, slots=True)
class Config:
    group: str
    score: int = 75
    length: int = 72
    penalty: int = 10
    entry_cap: D = D(".002")
    ioc_atr: D = D(".10")
    normal_atr: D = D("1.5")
    backup_atr: D = D("2.5")
    trail_atr: D = D("1.5")
    backup_trail: D = D(2)
    be_r: D = D(1)
    trail_r: D = D(2)
    fee: D = D(".0005")
    impact: D = D(".0003")
    market_impact: D = D(".001")
    participation: D = D(".01")
    delay: int = 1
    max_adds: int = 0
    severe: D = D(".10")
    reserve: D = D(".2")
    buffer: D = D(".01")
    weak_periods: int = 2

    def __post_init__(self):
        if (
            self.group not in GROUPS
            or self.score not in (70, 75, 80)
            or self.length not in (72, 168)
            or self.penalty not in (10, 20)
            or self.delay < 1
            or self.delay >= 5
            or self.entry_cap not in (D(".001"), D(".002"), D(".003"), D(".005"))
            or not 0 < self.participation <= 1
            or not 0 <= self.fee < 1
            or not 0 <= self.impact <= self.market_impact < 1
            or not 0 < self.normal_atr <= self.backup_atr
            or not 0 < self.trail_atr <= self.backup_trail
            or self.weak_periods not in (1, 2)
            or self.be_r >= self.trail_r
        ):
            raise Denied("回放候选参数无效")
        self.limits()

    def limits(self):
        return StudyLimits(self.group[0], self.reserve, self.buffer, self.max_adds, 2000)

    def terms(self, equity: D, available: D, mark: D, side: Side) -> Terms:
        # 演练代理值，不表示交易所强平估价。无档位证据时绝不传入执行环境。
        adverse = {1: mark * (1 - side * D(".98")), 2: mark * (1 - side * D(".48"))}
        return Terms(
            equity,
            available,
            mark,
            self.fee,
            mark * self.market_impact,
            mark * self.market_impact * 3,
            adverse,
        )


def round_tick(value: D, tick: D, up: bool) -> D:
    return (value / tick).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR) * tick


def match(
    price: D, side: Side, requested: D, volume: D, tick: D, lot: D, limit: D | None, cfg: Config
) -> tuple[D, D]:
    if min(price, requested, tick, lot) <= 0 or volume < 0:
        raise Denied("离线撮合输入无效")
    impact = cfg.impact if limit is not None else cfg.market_impact
    fill = round_tick(price * (1 + side * impact), tick, side == Side.LONG)
    if fill <= 0 or (limit is not None and side * (fill - limit) > 0):
        return D(0), D(0)
    return min(requested, floor_lot(volume * cfg.participation, lot)), fill
