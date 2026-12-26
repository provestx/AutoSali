"""离线候选阈值。冻结同一周期分母，BTC 不重复计入币池。"""

from decimal import Decimal as D

from autosali.market import FIVE
from autosali.models import Candle
from autosali.okx.wire import Rejected
from autosali.strategy import Distribution

from .breaker import level_for

BTC = "BTC-USDT-SWAP"
HISTORY = 30 * 24 * 12


class Monitor:
    def __init__(self, symbol: str):
        self.symbol = symbol
        self.moves = Distribution(HISTORY)
        self.volumes = Distribution(288)
        self.previous = None

    def update(self, c: Candle, *, volume_multiple: D | None = None) -> int | None:
        if (
            c.symbol != self.symbol
            or c.interval_ms != FIVE
            or not c.confirmed
            or c.start_ms % FIVE
            or c.close <= 0
            or c.quote_volume < 0
            or (volume_multiple is not None and volume_multiple <= 0)
        ):
            raise Rejected("五分钟行情未对齐或量价无效")
        if self.previous and c.start_ms != self.previous.end_ms:
            if c.start_ms < self.previous.end_ms:
                raise Rejected("异常监测输入重复或倒序")
            self.__init__(self.symbol)
        level = None
        if self.previous:
            move = c.close / self.previous.close - 1
            absolute = abs(move)
            if self.moves.ready() and self.volumes.ready():
                level = sum(absolute > self.moves.quantile(p) for p in (950, 990, 999))
                if volume_multiple is not None:
                    median = (self.volumes.sorted[143] + self.volumes.sorted[144]) / 2
                    if median <= 0:
                        level = None
                    elif c.quote_volume < median * volume_multiple:
                        level = 0
                if level and move < 0:
                    level = -level
            self.moves.append(absolute)
        self.volumes.append(c.quote_volume)
        self.previous = c
        return level


def decision(members: tuple[str, ...], anomalies: dict[str, int | None]) -> int | None:
    if len(members) != len(set(members)) or len(members) != 30:
        return None
    others = [anomalies.get(s) for s in members if s != BTC]
    if any(type(x) is not int or abs(x) > 3 for x in others):
        return None
    up = sum(x > 0 for x in others)
    down = sum(x < 0 for x in others)
    strength = sum(max(up, down) * 100 >= len(others) * p for p in (20, 35, 50))
    if strength and up == down:
        return None
    return level_for(anomalies.get(BTC), strength if up > down else -strength)
