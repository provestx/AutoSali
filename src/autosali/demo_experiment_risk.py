"""日频固定 BTC，短周期探索按本人确认的名义预算逐币限额。按模拟专户实测费率、合约和杠杆复核。"""

from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext
from uuid import uuid4

from .demo_experiment import SYMBOL
from .demo_session_orders import QUOTE_MS
from .demo_three_strategy import FULL
from .ledger.types import Entry, Order
from .models import Side
from .okx.notices import banned_at
from .okx.products import catalog, intersection
from .okx.reviews import quarantined
from .okx.wire import Endpoint, Rejected, number, objects, single, timestamp
from .risk.portfolio import DEMO_ENTRY_FEE, DEMO_EXIT_COST, Exposure, StudyLimits, Terms, allocate
from .risk.sizing import affordable_lots, floor_lot, per_contract, risk_units

TARGETS = (0, 5, 10, 15, 20, 25)
SIZE_REASONS = (
    "budget",
    "exposure",
    "depth",
    "exitDepth",
    "tier",
    "exchange",
    "available",
    "margin",
    "risk",
    "lot",
)
D = Decimal
SIDES = {"buy": Side.LONG, "sell": Side.SHORT}

LIMITS = StudyLimits("A", D(".30"), D(".02"), 0, 1000)
STALE = "报价或专户条件已变化，禁止新增。"
UNSAFE = "无法核实最小张数、费率、逐仓杠杆、风险或盘口，禁止新增。"


def max_size(public, account, *, disclosed_only=False):
    # SWAP 的 IOC 与市价保护单均以张为单位。取公开及账户规格的较小上限。
    limits = (
        number(row.get(key), positive=True)
        for row in (public, account)
        for key in ("maxLmtSz", "maxMktSz", "maxStopSz", "maxTriggerSz")
        if not disclosed_only or key in row
    )
    return min(limits, default=None)


def _spec(reader, symbol, sized):
    query = {"instId": symbol, "instType": "SWAP"}
    public = single(reader.get(Endpoint.PUBLIC, **query))
    account = single(reader.get(Endpoint.PRODUCTS, **query))
    at = reader.server_ms()
    product = intersection(
        catalog([public], at), catalog([account], at), set(banned_at(at) | quarantined(at))
    ).products.get(symbol)
    family = symbol.removesuffix("-SWAP")
    if product is None or public.get("instFamily") != family:
        raise Rejected(UNSAFE)
    leverage = single(reader.get(Endpoint.LEVERAGE, instId=symbol, mgnMode="isolated"))
    lever = number(leverage.get("lever"), positive=True)
    tier = single(
        reader.get(Endpoint.TIERS, instType="SWAP", instFamily=family, tdMode="isolated", tier="1")
    )
    mmr = number(tier.get("mmr"), positive=True)
    if (
        leverage.get("instId") != symbol
        or leverage.get("mgnMode") != "isolated"
        or leverage.get("posSide") != "net"
        or lever != int(lever)
        or not 1
        <= lever
        <= min(10, product.max_leverage, number(tier.get("maxLever"), positive=True))
        or tier.get("instFamily") != family
        or tier.get("tier") != "1"
        or not number(tier.get("minSz"))
        <= product.minimum
        <= number(tier.get("maxSz"), positive=True)
        or mmr >= D(".05")
    ):
        raise Rejected(UNSAFE)
    fees = single(reader.get(Endpoint.FEES, instType="SWAP", instFamily=family))
    group = public.get("groupId")
    if not isinstance(group, str) or not group.isdigit() or fees.get("instType") != "SWAP":
        raise Rejected(UNSAFE)
    rate = single([g for g in objects(fees.get("feeGroup")) if g.get("groupId") == group])
    # 不把返佣当作扩大预算的收入。未提供有效专户费率时拒绝。
    fee = abs(number(rate.get("taker"), signed=True))
    if fee >= D(".01"):
        raise Rejected(UNSAFE)
    ceiling = max_size(public, account, disclosed_only=not sized)
    if not sized and ceiling is not None and ceiling < product.minimum:
        raise Rejected(UNSAFE)
    caps = {"exchange": ceiling, "tier": number(tier["maxSz"], positive=True)} if sized else {}
    return product, int(lever), mmr, fee, caps


LEVELS = 100
IOC = D(".0005")
EXIT_SLIP = D(".002")


def _limit(edge, direction, tick):
    # 买入价向下、卖出价向上取整，盘口筛选和实际委托共用同一限价。
    mode = ROUND_FLOOR if direction == Side.LONG else ROUND_CEILING
    with localcontext() as ctx:
        ctx.prec = 80
        return (edge * (1 + direction * IOC) / tick).to_integral_value(rounding=mode) * tick


def _levels(rows, sign, product, count):
    if not isinstance(rows, list) or not 1 <= len(rows) <= count:
        raise Rejected(STALE)
    levels = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 4:
            raise Rejected(STALE)
        px, qty = (number(value, positive=True) for value in row[:2])
        if count > 1 and (
            row[2] != "0"
            or not isinstance(row[3], str)
            or not row[3].isascii()
            or not row[3].isdigit()
            or not 1 <= len(row[3]) <= 16
            or int(row[3]) <= 0
            or qty % product.lot
            or (levels and sign * (px - levels[-1][0]) <= 0)
        ):
            raise Rejected(STALE)
        if px % product.tick:
            raise Rejected(STALE)
        levels.append((px, qty))
    return levels


def _weighted_price(levels, quantity):
    """用最终拟下张数按价优先吃单，最后一档只取需要的部分。"""
    if quantity <= 0:
        raise Rejected(STALE)
    with localcontext() as context:
        context.prec = 80
        remaining, value = quantity, D(0)
        for price, available in levels:
            used = min(available, remaining)
            value += used * price
            remaining -= used
            if not remaining:
                return value / quantity
    raise Rejected("入场限价内深度不足，禁止新增。")


def _quote(reader, product, direction, *, daily=False, depths=None, ladder=None):
    # 仅经固定模拟适配器按单一 instId 请求。OKX books 正常可不回显 instId。
    symbol = product.symbol
    if not isinstance(direction, Side) or min(product.tick, product.lot, product.minimum) <= 0:
        raise Rejected(STALE)
    count = 1 if daily else LEVELS
    marked = single(reader.get(Endpoint.MARK, instType="SWAP", instId=symbol))
    book = single(reader.get(Endpoint.BOOK, instId=symbol, sz=str(count)))
    at = reader.server_ms()
    first, last = sorted(timestamp(row.get("ts")) for row in (marked, book))
    if (
        marked.get("instId") != symbol
        or marked.get("instType") != "SWAP"
        or book.get("instId", symbol) != symbol
        or book.get("instType", "SWAP") != "SWAP"
        or not 0 <= at - last <= at - first < QUOTE_MS
    ):
        raise Rejected(STALE)
    mark = number(marked.get("markPx"), positive=True)
    with localcontext() as ctx:
        ctx.prec = 80
        bids = _levels(book.get("bids"), -1, product, count)
        asks = _levels(book.get("asks"), 1, product, count)
        bid, ask = bids[0][0], asks[0][0]
        if (
            bid >= ask
            or ask - bid > mark * D(".001")
            or max(abs(bid - mark), abs(ask - mark)) > mark * D(".002")
        ):
            raise Rejected(STALE)
        take, reverse = (asks, bids) if direction == Side.LONG else (bids, asks)
        edge = take[0][0]
        if daily:
            if take[0][1] < product.minimum:
                raise Rejected(STALE)
            depth = take[0][1]
        else:
            limit = _limit(edge, direction, product.tick)
            available = [(px, q) for px, q in take if direction * (px - limit) <= 0]
            if ladder is not None:
                ladder.extend(available)
            depth = sum(q for _, q in available)
            # 反向侧用于检验当前退出流动性，不是成交承诺。保留原保护滑点
            # 预算，同时限制相对标记价的偏离，不用反侧第一档替代入场量。
            exit_depth = sum(
                q
                for px, q in reverse
                if abs(px - reverse[0][0]) <= reverse[0][0] * EXIT_SLIP
                and abs(px - mark) <= mark * EXIT_SLIP
            )
            if depths is not None:
                depths.update(depth=depth, exitDepth=exit_depth)
    # 只复制本次已核清的模拟盘口，供成功生成开仓意图后的本地分析使用。
    if not daily and hasattr(reader, "_research_top"):
        reader._research_top = (bid, ask, book["ts"])
    return mark, edge, first, depth, (ask - bid) * 10000 / mark


class LeverageMismatch(Rejected):
    def __init__(self, actual):
        super().__init__("逐仓杠杆不符合签名要求")
        self.actual = actual


class PriceDrift(Rejected):
    """交易所价格暂时偏离。此时尚未生成或批准任何委托。"""


def proposal(
    reader,
    funds,
    side,
    target,
    *,
    reference=None,
    symbol=SYMBOL,
    other=None,
    target_percent=0,
    slots=1,
    sizing=None,
    settled=0,
    target_bps=None,
    exact_units=None,
    entry_limits=None,
    bounded=False,
    allowed_levels=(1,),
):
    if (
        type(target_percent) is not int
        or target_percent not in (*TARGETS, FULL)
        or type(slots) is not int
        or not 1 <= slots <= 5
        or (target_percent and reference is None)
    ):
        raise Rejected(UNSAFE)
    if symbol != SYMBOL and reference is None:
        raise Rejected(UNSAFE)
    if side not in SIDES:
        raise Rejected(UNSAFE)
    direction = SIDES[side]
    product, leverage, mmr, fee, caps = _spec(reader, symbol, target_percent)
    if bounded and not (
        type(allowed_levels) is tuple
        and all(type(v) is int and 1 <= v <= 3 for v in allowed_levels)
        and leverage in allowed_levels
    ):
        raise LeverageMismatch(leverage)
    depths, ladder = {}, []
    mark, edge, quote, _, spread = _quote(
        reader, product, direction, daily=reference is None, depths=depths, ladder=ladder
    )
    if reference is not None and not target_percent and min(depths.values()) < product.minimum:
        raise Rejected(STALE)

    def rounded(price, up):
        return (price / product.tick).to_integral_value(
            rounding=ROUND_CEILING if up else ROUND_FLOOR
        ) * product.tick

    price = _limit(edge, direction, product.tick)
    # 探索仍限制双边费率和相对预测基准的价格漂移。10 基点另作冻结对照。
    if reference is not None and fee > D(".0005"):
        raise Rejected("单侧费率超过五基点，未提交。")
    if reference is not None and abs(mark - reference) > reference * D(".002"):
        raise PriceDrift("标记价格偏离预测基准超过二十基点。")
    normal = rounded(mark * (1 - direction * D(".01")), direction == Side.LONG)
    backup = rounded(mark * (1 - direction * D(".02")), direction == Side.LONG)
    # 首档逐仓 USDT 线性合约估算，开仓及强平成本均向不利方向留出余量。
    risk_fee = max(fee, DEMO_ENTRY_FEE)
    liquidation = (
        price * (1 - direction * (D(1) / leverage - risk_fee)) / (1 - direction * (mmr + risk_fee))
    )
    if not direction * (normal - backup) > 0:
        raise Rejected(UNSAFE)
    terms = Terms(
        funds.equity,
        funds.available,
        mark,
        risk_fee,
        price * EXIT_SLIP,
        max(mark * D(".02"), abs(edge - mark) * 3),
        {leverage: liquidation},
    )
    requested = product.minimum
    committed = D(0)
    if target_percent:
        from .demo_portfolio import ENTRY_FACTOR, GROSS, cash_plan

        held = other or Exposure()
        unit = max(mark, price) * product.contract_value
        # 名义限额不随杠杆上调。按一倍给既有敞口及新增量留足资金。
        margin = unit * ((D(1) if bounded else D(1) / leverage) + risk_fee)
        if bounded:
            shadow = max(D(0), held.notional - held.margin)
            if funds.available - shadow <= funds.equity * LIMITS.reserve_rate:
                raise Rejected(UNSAFE)
            committed = shadow
        if target_percent == FULL:
            _, seat, left = cash_plan(funds, held, slots, settled)
            cash_unit = margin + unit * DEMO_EXIT_COST
            # 可用余额已扣实仓。本席只可使用其等份和扣除其他最坏预占后的剩余资金中较小的一项。
            committed = max(D(0), funds.available - min(left, seat))
            desired = seat / cash_unit
            ceiling = funds.equity * ENTRY_FACTOR
            exposure_cap = min(ceiling * GROSS, ceiling / slots, ceiling - held.notional) / unit
            margin_cap = left / cash_unit
        else:
            target_usdt = funds.equity * target_percent / 100
            desired = target_usdt / slots / unit
            exposure_cap = (target_usdt - held.notional) / unit
            margin_cap = (
                min(funds.equity * GROSS / slots, funds.equity * GROSS - held.margin) / margin
            )
        # 签名意图只能收紧用户分席预算，先取交集再按步长向下取整。
        if target_bps is not None:
            if type(target_bps) is not int or not 1 <= target_bps <= 10000:
                raise Rejected(UNSAFE)
            exposure_cap = min(exposure_cap, funds.equity * target_bps / 10000 / unit)
        if entry_limits is not None:
            # 先缩至原冻结额度内的可执行整手，再照常核对风险、深度和费用。
            cash_limit, units_limit = entry_limits
            if not all(type(x) is Decimal and x.is_finite() and x > 0 for x in entry_limits):
                raise Rejected(UNSAFE)
            lots = affordable_lots(cash_limit, unit, product.lot)
            if target_bps is not None:
                current = affordable_lots(funds.equity * target_bps / 10000, unit, product.lot)
                exposure_cap = min(exposure_cap, current)
            if sizing is not None and min(exposure_cap, lots, units_limit) < product.minimum:
                sizing["entryShortfall"] = (
                    "units"
                    if units_limit < product.minimum
                    else "cash"
                    if lots < product.minimum
                    else "budget"
                )
            exposure_cap = min(exposure_cap, lots, units_limit)
        # 两套风险预算与 allocate 使用同一公式；最终仍由 allocate 复核。
        risk = risk_units(
            funds.equity,
            held.normal,
            held.backup,
            *(
                per_contract(product, direction, price, stop, risk_fee, terms.slippage)
                for stop in (normal, backup)
            ),
            product.lot,
            product.minimum,
        )
        caps.update(
            budget=desired,
            exposure=exposure_cap,
            **depths,
            risk=risk,
            available=(
                funds.available / cash_unit
                if target_percent == FULL
                else (funds.available - committed - funds.equity * LIMITS.reserve_rate) / margin
            ),
            margin=margin_cap,
        )
        reason = min(caps, key=caps.get)
        requested = floor_lot(caps[reason], product.lot)
        if reason == "budget" and requested < desired:
            reason = "lot"
        if sizing is not None:
            sizing.update(
                targetQty=format(floor_lot(desired, product.lot), "f"),
                sizeReason=reason,
                plannedQty="0",
                sizeCaps={k: format(floor_lot(v, product.lot), "f") for k, v in caps.items()},
            )
        if requested < product.minimum:
            raise Rejected(UNSAFE)
    if exact_units is not None:
        # 配对仅可收紧既有预算。任何一项上限导致缩量时须由整组重新定价。
        if not (
            type(exact_units) is Decimal
            and exact_units.is_finite()
            and target_percent in TARGETS[1:]
            and target_bps is not None
            and product.minimum <= exact_units <= requested
            and exact_units % product.lot == 0
        ):
            raise Rejected(UNSAFE)
        requested = exact_units
    entry = Entry(product, direction, 1, target, requested, price, normal, backup, terms)
    plan = allocate(
        product,
        direction,
        price,
        normal,
        backup,
        terms,
        LIMITS,
        other or Exposure(),
        Exposure(),
        committed,
        requested,
        demo_cash=target_percent == FULL,
    )
    if exact_units is not None and plan.quantity != exact_units:
        raise Rejected(UNSAFE)
    if target_percent and sizing is not None:
        sizing["plannedQty"] = format(plan.quantity, "f")
        if plan.quantity < requested:
            sizing["sizeReason"] = "risk"
    if not product.minimum <= plan.quantity <= requested or plan.leverage != leverage:
        raise Rejected(UNSAFE)
    if reference is not None and sizing is not None:
        vwap = _weighted_price(ladder, plan.quantity)
        # 沿用首档偏离的保守下限。冲击仅作归因，不能在门槛里重复相加。
        slip = max(abs(edge - mark), abs(vwap - mark)) * 10000 / mark
        sizing.update(
            entryVwap=format(vwap, "f"),
            entryQuoteAt=quote,
            entryImpactBps=format(abs(vwap - edge) * 10000 / mark, ".10f"),
            entryDriftBps=format((mark - reference) * 10000 / reference, ".10f"),
            entryFeeBps=format(fee * 10000, "f"),
            entrySpreadBps=format(spread, "f" if entry_limits else ".10f"),
            entrySlipBps=format(slip, "f" if entry_limits else ".10f"),
        )
    order = Order(
        uuid4().hex,
        symbol,
        direction,
        1,
        plan.quantity,
        reader.server_ms(),
        False,
        True,
        price,
        signal=entry,
        reservation=plan.exposure,
        leverage=leverage,
    )
    return order, quote
