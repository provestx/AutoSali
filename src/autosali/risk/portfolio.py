"""风险计算先于名义规模和杠杆。候选参数只能在离线调用方显式提供。"""

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from autosali.models import Instrument, Side

from .sizing import (
    SINGLE_BACKUP,
    SINGLE_NORMAL,
    TOTAL_BACKUP,
    TOTAL_NORMAL,
    ZERO,
    _numbers,
    floor_lot,
    leverage_plan,
    per_contract,
    risk_units,
)

D = Decimal
# 仅用于本人确认的 OKX 三分钟模拟资金分配。每单位名义额均预留，不能作为可配置的零预留。
DEMO_ENTRY_FEE = D(".001")
DEMO_EXIT_COST = D(".003")
CAPS = {"A": (D(".25"), D("1")), "B": (D(".50"), D("1.50")), "C": (D("1"), D("2"))}


class Denied(ValueError):
    """风险拒绝不改变账本。"""


@dataclass(frozen=True, slots=True)
class StudyLimits:
    tier: str
    reserve_rate: Decimal
    floor_rate: Decimal
    max_adds: int
    protection_ms: int

    def __post_init__(self):
        if (
            self.tier not in CAPS
            or self.reserve_rate not in (D(".1"), D(".2"), D(".3"))
            or self.floor_rate not in (D(".005"), D(".01"), D(".02"))
            or type(self.max_adds) is not int
            or self.max_adds not in (0, 1, 2, 4)
            or self.protection_ms not in (1000, 2000, 3000)
        ):
            raise Denied("配置不在离线候选网格内")


@dataclass(frozen=True, slots=True)
class Exposure:
    normal: Decimal = ZERO
    backup: Decimal = ZERO
    notional: Decimal = ZERO
    margin: Decimal = ZERO

    def __post_init__(self):
        _numbers(self.normal, self.backup, self.notional, self.margin)

    def __add__(self, other: "Exposure") -> "Exposure":
        return Exposure(
            self.normal + other.normal,
            self.backup + other.backup,
            self.notional + other.notional,
            self.margin + other.margin,
        )

    def scale(self, factor: Decimal) -> "Exposure":
        _numbers(factor)
        return Exposure(
            self.normal * factor, self.backup * factor, self.notional * factor, self.margin * factor
        )


@dataclass(frozen=True, slots=True)
class Terms:
    equity: Decimal
    available: Decimal
    mark: Decimal
    fee_rate: Decimal
    slippage: Decimal
    dynamic_buffer: Decimal
    liquidation: dict[int, Decimal]
    high_confidence: bool = False

    def __post_init__(self):
        _numbers(
            self.equity,
            self.available,
            self.mark,
            self.fee_rate,
            self.slippage,
            self.dynamic_buffer,
        )
        if not min(self.equity, self.mark) or self.fee_rate >= 1 or not self.liquidation:
            raise Denied("账户、费率或强平估价缺失")


@dataclass(frozen=True, slots=True)
class Allocation:
    quantity: Decimal
    leverage: int
    exposure: Exposure


def ioc_price(
    side: Side,
    reference: Decimal,
    atr: Decimal,
    multiple: Decimal,
    cap: Decimal,
    tick: Decimal,
    *,
    reduce_only=False,
) -> Decimal:
    """买入最高价向下取整，卖出最低价向上取整。退出时买卖方向相反。"""
    _numbers(reference, atr, multiple, cap, tick)
    if not isinstance(side, Side) or not min(reference, atr, multiple, cap, tick) or cap >= 1:
        raise Denied("无效限价参数")
    sign = -side if reduce_only else side
    worst = reference + sign * min(atr * multiple, reference * cap)
    mode = ROUND_FLOOR if sign > 0 else ROUND_CEILING
    price = (worst / tick).to_integral_value(rounding=mode) * tick
    if price <= 0:
        raise Denied("限价低于最小档位")
    return price


def fits(limits: StudyLimits, equity: Decimal, own: Exposure, total: Exposure) -> bool:
    _numbers(equity)
    single, gross = CAPS[limits.tier]
    return (
        equity > 0
        and own.normal <= equity * SINGLE_NORMAL
        and own.backup <= equity * SINGLE_BACKUP
        and total.normal <= equity * TOTAL_NORMAL
        and total.backup <= equity * TOTAL_BACKUP
        and own.notional <= single * equity
        and total.notional <= gross * equity
    )


def allocate(
    instrument: Instrument,
    side: Side,
    entry: Decimal,
    normal: Decimal,
    backup: Decimal,
    terms: Terms,
    limits: StudyLimits,
    other: Exposure,
    own: Exposure,
    pending_margin: Decimal,
    requested: Decimal,
    *,
    adding=False,
    demo_cash=False,
) -> Allocation:
    """other 含其他合约最坏在途风险。available 已扣实际仓位，未扣本系统新增预占。"""
    _numbers(
        entry,
        normal,
        backup,
        pending_margin,
        requested,
        instrument.tick,
        instrument.lot,
        instrument.minimum,
        instrument.contract_value,
        instrument.max_leverage,
    )
    if (
        not isinstance(side, Side)
        or not min(
            entry,
            normal,
            backup,
            instrument.tick,
            instrument.lot,
            instrument.minimum,
            instrument.contract_value,
            instrument.max_leverage,
        )
        or any(p % instrument.tick for p in (entry, normal, backup))
        or side * (normal - backup) < 0
        or side * (terms.mark - normal) <= 0
        or (not adding and side * (entry - normal) <= 0)
    ):
        raise Denied("价格、步长或双止损方向不符")
    total = other + own
    if not fits(limits, terms.equity, own, total):
        raise Denied("已有敞口超限，禁止新增")
    per = [
        per_contract(instrument, side, entry, s, terms.fee_rate, terms.slippage)
        for s in (normal, backup)
    ]
    units = risk_units(
        terms.equity,
        total.normal,
        total.backup,
        *per,
        instrument.lot,
        instrument.minimum,
        own.normal,
        own.backup,
    )
    # 即便两条保护均计划盈利，也只能在合并仓位保本加仓时使用显式剩余额度。
    if adding and not any(per):
        units = requested
    single, gross = CAPS[limits.tier]
    face = instrument.contract_value
    price = max(terms.mark, entry)
    headroom = min(terms.equity * single - own.notional, terms.equity * gross - total.notional)
    units = floor_lot(min(requested, units, headroom / (price * face)), instrument.lot)
    available = max(ZERO, terms.available - pending_margin)
    if demo_cash:
        if (
            demo_cash is not True
            or adding
            or own != Exposure()
            or limits != StudyLimits("A", D(".30"), D(".02"), 0, 1000)
            or terms.fee_rate != DEMO_ENTRY_FEE
            or len(terms.liquidation) != 1
            or not all(type(k) is int and 1 <= k <= 10 for k in terms.liquidation)
        ):
            raise Denied("模拟资金分配超出确认范围")
        # 实际可用已扣其他预占。按不利价格保留本次退出费用与滑点，开仓费另计。
        reserve = units * face * price * DEMO_EXIT_COST
        fee_price = price
    else:
        reserve = terms.equity * limits.reserve_rate
        fee_price = entry
    estimates = {
        k: v
        for k, v in terms.liquidation.items()
        if type(k) is int and (k < 100 or terms.high_confidence is True)
    }
    if units < instrument.minimum:
        raise Denied("两项预算或名义额度不足")
    # 预先保留预计新增手续费。保证金估算使用不利价格，缓冲用同期标记价。
    quantity, leverage = leverage_plan(
        instrument,
        side,
        units,
        terms.mark,
        backup,
        available,
        reserve + fee_price * face * units * terms.fee_rate,
        limits.floor_rate,
        terms.dynamic_buffer,
        estimates,
        margin_price=price,
    )
    if not leverage or quantity < instrument.minimum:
        raise Denied("强平缓冲或可用保证金不足")
    notional = quantity * face * price
    extra = Exposure(
        per[0] * quantity,
        per[1] * quantity,
        notional,
        notional / leverage + fee_price * face * quantity * terms.fee_rate,
    )
    if reserve + extra.margin > available or not fits(
        limits, terms.equity, own + extra, total + extra
    ):
        raise Denied("取整后风险复核未通过")
    return Allocation(quantity, leverage, extra)
