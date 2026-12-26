"""核心领域类型。所有时间为 UTC 毫秒，资金、价格和张数均为 Decimal。"""

from dataclasses import dataclass
from decimal import Decimal
from enum import IntEnum


class Side(IntEnum):
    LONG = 1
    SHORT = -1


@dataclass(frozen=True, slots=True)
class Instrument:
    symbol: str
    contract_value: Decimal
    lot: Decimal
    minimum: Decimal
    tick: Decimal
    max_leverage: Decimal
    listed_ms: int


@dataclass(frozen=True, slots=True)
class Candle:
    symbol: str
    start_ms: int
    interval_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    quote_volume: Decimal
    confirmed: bool

    @property
    def end_ms(self) -> int:
        return self.start_ms + self.interval_ms
