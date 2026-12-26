"""订单意图、实际成交、保护证据与已核实余仓分别建模。"""

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from autosali.models import Instrument, Side
from autosali.risk.portfolio import Denied, Exposure, Terms
from autosali.risk.sizing import ZERO, break_even


class Status(StrEnum):
    RESERVED = "reserved"
    ACCEPTED = "accepted"
    UNKNOWN = "unknown"
    PARTIAL = "partial"
    TERMINAL = "terminal"


class Reason(StrEnum):
    TRAIL = "移动止盈"
    REVERSAL = "趋势反转"
    OFF_POOL = "池外转弱"
    DELIST = "下架有序退出"
    CAP = "超限减仓"
    HALF = "二级减半"
    STOP = "止损"
    EXPIRED = "临近下架"
    UNPROTECTED = "保护不足"
    EMERGENCY = "紧急平仓"
    FLAT = "三级全平"

    @property
    def priority(self) -> int:
        if self in (Reason.FLAT, Reason.STOP, Reason.EXPIRED, Reason.UNPROTECTED, Reason.EMERGENCY):
            return 0
        if self in (Reason.HALF, Reason.CAP):
            return 1
        return 2


@dataclass(frozen=True, slots=True)
class Entry:
    instrument: Instrument
    side: Side
    version: int
    close_ms: int
    requested: Decimal
    limit: Decimal
    normal: Decimal
    backup: Decimal
    terms: Terms
    strong: bool = False


@dataclass(frozen=True, slots=True)
class Protection:
    symbol: str
    direction: Side
    trigger: Decimal
    quantity: Decimal
    trigger_type: str
    active: bool
    reduce_only: bool
    market: bool
    algo_id: str
    at_ms: int
    close_fraction: bool = False


@dataclass(slots=True)
class Position:
    instrument: Instrument
    version: int
    side: Side
    quantity: Decimal
    average: Decimal
    first: Decimal
    normal: Decimal
    backup: Decimal
    paid_costs: Decimal
    fee_rate: Decimal
    slippage: Decimal
    mark: Decimal
    leverage: int
    added: Decimal = ZERO
    adds: int = 0
    stage: str = "initial"
    checked: bool = False
    protection: Protection | None = None
    unprotected_since: int | None = None
    retried: bool = False
    safety_checked: bool = False
    changed_ms: int = 0
    reference: Decimal | None = None
    initial_r: Decimal | None = None
    peak: Decimal | None = None

    def invalidate(self, at: int):
        self.checked = False
        self.safety_checked = False
        self.changed_ms = max(self.changed_ms, at)
        self.protection = None
        if self.quantity > 0 and self.unprotected_since is None:
            self.unprotected_since = at

    def breakeven(self) -> Decimal:
        return break_even(
            self.instrument,
            self.side,
            self.average,
            self.quantity,
            self.paid_costs,
            self.fee_rate,
            self.slippage,
        )

    def risk(self) -> Exposure:
        if self.quantity == 0:
            return Exposure()

        def loss(price):
            # 用实际已付成本代替按平均价估算的开仓费用，整仓损失不小于零。
            execution = price - self.side * self.slippage
            if execution <= 0:
                raise Denied("无法估计止损成交价")
            size = self.quantity * self.instrument.contract_value
            return max(
                ZERO,
                self.paid_costs
                + size * (self.side * (self.average - execution) + execution * self.fee_rate),
            )

        value = self.quantity * self.instrument.contract_value * self.mark
        if self.leverage < 1:
            raise Denied("缺少实仓杠杆")
        return Exposure(loss(self.normal), loss(self.backup), value, value / self.leverage)


@dataclass(slots=True)
class Order:
    client_id: str
    symbol: str
    side: Side
    version: int
    quantity: Decimal
    created_ms: int
    reduce_only: bool
    ioc: bool
    price: Decimal | None
    signal: Entry | None = None
    adding: bool = False
    reservation: Exposure = field(default_factory=Exposure)
    leverage: int = 0
    filled: Decimal = ZERO
    status: Status = Status.RESERVED
    cancel_required: bool = False
    exchange_id: str = ""

    @property
    def pending(self) -> bool:
        return self.status != Status.TERMINAL

    def remainder_risk(self) -> Exposure:
        if not self.pending or self.reduce_only:
            return Exposure()
        return self.reservation.scale((self.quantity - self.filled) / self.quantity)


@dataclass(slots=True)
class Exit:
    target: Decimal
    reason: Reason
    ioc_used: bool = False
    blocked: bool = False


@dataclass(frozen=True, slots=True)
class Fill:
    trade_id: str
    client_id: str
    quantity: Decimal
    price: Decimal
    fee: Decimal
    at_ms: int
