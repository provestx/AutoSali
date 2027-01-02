"""组合回放和风险账本共用。金额为 USDT，数量为张，价差为绝对价格。"""

from decimal import Decimal, localcontext

from autosali.models import Instrument, Side

ZERO = Decimal(0)
SINGLE_NORMAL = Decimal("0.005")
SINGLE_BACKUP = Decimal("0.01")
TOTAL_NORMAL = Decimal("0.025")
TOTAL_BACKUP = Decimal("0.05")


def _numbers(*values: Decimal) -> None:
    if any(not isinstance(x, Decimal) or not x.is_finite() or x < 0 for x in values):
        raise ValueError("缺失、负数或非十进制风控输入")


def floor_lot(quantity: Decimal, lot: Decimal) -> Decimal:
    _numbers(lot)
    if not lot or not isinstance(quantity, Decimal) or not quantity.is_finite():
        raise ValueError("张数或步长无效")
    return (max(quantity, ZERO) // lot) * lot


def affordable_lots(cash: Decimal, unit: Decimal, lot: Decimal) -> Decimal:
    """按整手金额直接向下取整，避免先除单价舍入到下一手。"""
    _numbers(cash, unit, lot)
    if not unit or not lot:
        raise ValueError("单价或步长无效")
    with localcontext() as ctx:
        ctx.prec = 160
        return cash // (unit * lot) * lot


def per_contract(
    instrument: Instrument,
    side: Side,
    entry: Decimal,
    stop: Decimal,
    fee_rate: Decimal,
    slippage: Decimal,
) -> Decimal:
    """含开平双边费用，入场已按最不利 IOC 价格，退出额外计滑点。"""
    _numbers(instrument.contract_value, entry, stop, fee_rate, slippage)
    if not isinstance(side, Side):
        raise TypeError("方向无效")
    execution = stop - side * slippage
    if min(instrument.contract_value, entry, stop, execution) <= 0 or fee_rate >= 1:
        raise ValueError("面值、成交价或费率无效")
    cost = (entry + execution) * fee_rate
    return instrument.contract_value * max(ZERO, side * (entry - execution) + cost)


def risk_units(
    equity: Decimal,
    used_normal: Decimal,
    used_backup: Decimal,
    per_normal: Decimal,
    per_backup: Decimal,
    lot: Decimal,
    minimum: Decimal,
    own_normal: Decimal = ZERO,
    own_backup: Decimal = ZERO,
) -> Decimal:
    """used 包含本币及待核实在途风险。风险额度绝不跨情景抵扣。"""
    _numbers(
        equity,
        used_normal,
        used_backup,
        per_normal,
        per_backup,
        lot,
        minimum,
        own_normal,
        own_backup,
    )
    if own_normal > used_normal or own_backup > used_backup or not min(lot, minimum):
        raise ValueError("预算快照或合约精度不一致")
    a = min(equity * SINGLE_NORMAL - own_normal, equity * TOTAL_NORMAL - used_normal)
    b = min(equity * SINGLE_BACKUP - own_backup, equity * TOTAL_BACKUP - used_backup)
    if min(a, b) < 0 or max(per_normal, per_backup) == 0:
        return ZERO
    limits = [value / unit for value, unit in ((a, per_normal), (b, per_backup)) if unit]
    units = floor_lot(min(limits), lot)
    # 除法舍入恰好跨越步长时，仍以乘回后的预算为准。
    if units * per_normal > a or units * per_backup > b:
        units -= lot
    return units if units >= minimum else ZERO


def covered(side: Side, normal: Decimal, backup: Decimal, breakeven: Decimal) -> bool:
    """两道止损必须分别达到合并整仓的保本价。"""
    if any(
        not isinstance(x, Decimal) or not x.is_finite() or x <= 0
        for x in (normal, backup, breakeven)
    ):
        return False
    return (
        isinstance(side, Side)
        and min((normal - breakeven) * side, (backup - breakeven) * side) >= 0
    )


def break_even(
    instrument: Instrument,
    side: Side,
    average: Decimal,
    quantity: Decimal,
    paid_costs: Decimal,
    fee_rate: Decimal,
    slippage: Decimal,
) -> Decimal:
    """paid_costs 包括已付费用、预计新增费用和未覆盖的资金费，不计入未实现利润。"""
    _numbers(average, quantity, paid_costs, fee_rate, slippage, instrument.contract_value)
    if min(average, quantity, instrument.contract_value) <= 0 or fee_rate >= 1:
        raise ValueError("无法估算保本价")
    base_cost = paid_costs / (quantity * instrument.contract_value)
    return (average + side * base_cost) / (1 - side * fee_rate) + side * slippage


def add_limit(
    first: Decimal,
    added: Decimal,
    count: int,
    max_adds: int,
    lot: Decimal,
) -> Decimal:
    _numbers(first, added)
    if max_adds not in (0, 1, 2, 4) or count < 0:
        raise ValueError("加仓次数不在试验网格中")
    if count >= max_adds:
        return ZERO
    return floor_lot(min(first / max_adds, first - added), lot)


def advance_stops(
    side: Side,
    reference: Decimal,
    initial_r: Decimal,
    mark: Decimal,
    atr: Decimal,
    normal: Decimal,
    backup: Decimal,
    breakeven: Decimal,
    be_r: Decimal,
    trail_r: Decimal,
    trail_multiple: Decimal,
    backup_multiple: Decimal,
) -> tuple[Decimal, Decimal, str]:
    """用迄今最有利标记价更新目标线。目标值不能代表交易所已确认的保护。"""
    inputs = (
        reference,
        initial_r,
        mark,
        atr,
        normal,
        backup,
        breakeven,
        be_r,
        trail_r,
        trail_multiple,
        backup_multiple,
    )
    _numbers(*inputs)
    if not min(inputs) or be_r >= trail_r or trail_multiple > backup_multiple:
        raise ValueError("止损阶段或倍数无效")
    move = side * (mark - reference)
    if move < be_r * initial_r:
        return normal, backup, "initial"
    tighten = max if side == Side.LONG else min
    normal, backup = tighten(normal, breakeven), tighten(backup, breakeven)
    if move < trail_r * initial_r:
        return normal, backup, "breakeven"
    return (
        tighten(normal, mark - side * atr * trail_multiple),
        tighten(backup, mark - side * atr * backup_multiple),
        "trailing",
    )


def leverage_plan(
    instrument: Instrument,
    side: Side,
    quantity: Decimal,
    mark: Decimal,
    backup: Decimal,
    available: Decimal,
    reserve: Decimal,
    fixed_buffer: Decimal,
    dynamic_buffer: Decimal,
    liquidation: dict[int, Decimal],
    *,
    margin_price: Decimal | None = None,
) -> tuple[Decimal, int]:
    """上游只传经账户、仓位档位、置信度筛选的杠杆及该规模的不利强平估价。

    先满足目标张数，再取满足条件的最低杠杆。缩量时上游须按新档位复核。
    """
    _numbers(
        quantity,
        mark,
        backup,
        available,
        reserve,
        fixed_buffer,
        dynamic_buffer,
        instrument.contract_value,
        instrument.minimum,
    )
    if not min(mark, backup, instrument.contract_value, instrument.minimum) or available <= reserve:
        return ZERO, 0
    margin_price = mark if margin_price is None else margin_price
    _numbers(margin_price)
    if not margin_price or not isinstance(side, Side):
        raise ValueError("保证金价格或方向无效")
    required = max(mark * fixed_buffer, dynamic_buffer)
    best = (ZERO, 0)
    for leverage, price in sorted(liquidation.items()):
        if type(leverage) is not int or not 1 <= leverage <= min(instrument.max_leverage, 100):
            continue
        if not isinstance(price, Decimal) or not price.is_finite() or price < 0:
            continue
        if side * (backup - price) < required:
            continue
        max_units = (available - reserve) * leverage / (margin_price * instrument.contract_value)
        units = floor_lot(min(quantity, max_units), instrument.lot)
        if units >= instrument.minimum and units > best[0]:
            best = units, leverage
    return best
