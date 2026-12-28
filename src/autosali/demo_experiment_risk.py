"""日频固定 BTC，三分钟独立探索仅允许单个合格合约最小张数首仓。按模拟专户实测费率、合约和杠杆复核。"""

from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from uuid import uuid4

from .demo_experiment import SYMBOL
from .demo_session_orders import QUOTE_MS
from .ledger.types import Entry, Order
from .models import Side
from .okx.notices import banned_at
from .okx.products import catalog, intersection
from .okx.reviews import quarantined
from .okx.wire import Endpoint, Rejected, number, objects, single, timestamp
from .risk.portfolio import Exposure, StudyLimits, Terms, allocate

D = Decimal
SIDES = {"buy": Side.LONG, "sell": Side.SHORT}

LIMITS = StudyLimits("A", D(".30"), D(".02"), 0, 1000)
STALE = "报价或专户条件已变化，禁止新增。"
UNSAFE = "无法核实最小张数、费率、逐仓杠杆、风险或盘口，禁止新增。"


def _spec(reader, symbol):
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
    return product, int(lever), mmr, fee


def _quote(reader, product, direction):
    symbol = product.symbol
    marked = single(reader.get(Endpoint.MARK, instType="SWAP", instId=symbol))
    book = single(reader.get(Endpoint.BOOK, instId=symbol, sz="1"))
    at = reader.server_ms()
    first, last = sorted(timestamp(row.get("ts")) for row in (marked, book))
    if (
        marked.get("instId") != symbol
        or marked.get("instType") != "SWAP"
        or not 0 <= at - last <= at - first < QUOTE_MS
    ):
        raise Rejected(STALE)
    mark = number(marked.get("markPx"), positive=True)

    def top(key):
        rows = book.get(key)
        if (
            not isinstance(rows, list)
            or len(rows) != 1
            or not isinstance(rows[0], list)
            or len(rows[0]) != 4
        ):
            raise Rejected(STALE)
        return number(rows[0][0], positive=True), number(rows[0][1], positive=True)

    (bid, bsize), (ask, asize) = top("bids"), top("asks")
    if (
        bid >= ask
        or ask - bid > mark * D(".001")
        or max(abs(bid - mark), abs(ask - mark)) > mark * D(".002")
        or any(px % product.tick for px in (bid, ask))
        or (asize if direction == Side.LONG else bsize) < product.minimum
    ):
        raise Rejected(STALE)
    return mark, ask if direction == Side.LONG else bid, first


def proposal(reader, funds, side, target, *, reference=None, symbol=SYMBOL, other=None):
    if symbol != SYMBOL and reference is None:
        raise Rejected(UNSAFE)
    if side not in SIDES:
        raise Rejected(UNSAFE)
    direction = SIDES[side]
    product, leverage, mmr, fee = _spec(reader, symbol)
    mark, edge, quote = _quote(reader, product, direction)

    def rounded(price, up):
        return (price / product.tick).to_integral_value(
            rounding=ROUND_CEILING if up else ROUND_FLOOR
        ) * product.tick

    # 买卖双方仅容忍一档小偏差。价格向有利方向取整，保护向靠近当前标记价取整。
    price = rounded(edge * (1 + direction * D(".0005")), direction == Side.SHORT)
    # 探索仍限制双边费率和相对预测基准的价格漂移。10 基点另作冻结对照。
    if reference is not None and fee > D(".0005"):
        raise Rejected("单侧费率超过五基点，未提交。")
    if reference is not None and abs(mark - reference) > reference * D(".002"):
        raise Rejected("标记价格偏离预测基准超过二十基点。")
    normal = rounded(mark * (1 - direction * D(".01")), direction == Side.LONG)
    backup = rounded(mark * (1 - direction * D(".02")), direction == Side.LONG)
    # 首档逐仓 USDT 线性合约估算，开仓及强平成本均向不利方向留出余量。
    risk_fee = max(fee, D(".001"))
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
        price * D(".002"),
        max(mark * D(".02"), abs(edge - mark) * 3),
        {leverage: liquidation},
    )
    entry = Entry(product, direction, 1, target, product.minimum, price, normal, backup, terms)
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
        D(0),
        product.minimum,
    )
    if plan.quantity != product.minimum or plan.leverage != leverage:
        raise Rejected(UNSAFE)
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
