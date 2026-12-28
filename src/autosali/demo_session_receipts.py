"""核对模拟盘 REST 回执。累计量、逐笔成交、实际净仓和保护分别取证。"""

from dataclasses import dataclass
from decimal import Decimal

from .ledger.types import Order
from .models import Side
from .okx.contracts import identifier, order_update, stop_evidence
from .okx.wire import Rejected, check_symbol, number, objects, timestamp

RECEIPT_CHECKS = {
    "receipt_total": "逐笔成交量合计与 accFillSz 尚未对齐",
    "receipt_missing_stamp": "委托 uTime 尚未返回",
    "receipt_stamp": "委托 uTime 晚于本次核验时钟",
    "receipt_fill_time": "逐笔 fillTime 晚于本次核验时钟",
    "receipt_order": "委托归属、方向、状态或累计量不符",
    "receipt_regression": "委托 uTime 早于意图或累计量倒退",
    "receipt_identity": "逐笔成交归属、方向或费用币种不符",
    "receipt_trade": "逐笔成交时间、标识、限价或盈亏冲突",
    "receipt_position": "委托终态与净仓快照尚未对齐",
    "receipt_orders": "原委托仍在普通挂单快照中",
    "receipt_stops": "原仓已平，保护单快照尚未撤销",
    "bar_rollover": "取回分钟线时已跨分钟，原锚点失效",
    "bar_skew": "交易所时钟与本机偏差超过一秒",
    "bar_anchor": "交易所与本机不在同一根分钟线",
}


class ReceiptCheck(Rejected):
    def __init__(self, check, *, retry=False):
        super().__init__(RECEIPT_CHECKS[check])
        self.diagnostic = check
        self.retry = retry


def optional_amount(row: dict, key: str) -> Decimal | None:
    value = row.get(key)
    return None if value in ("", None) else number(value, signed=True)


def accepted(row: dict, client_id: str) -> str:
    if row.get("clOrdId") != client_id or row.get("sCode") != "0":
        raise Rejected("未取得与本次委托对应的受理回执")
    return identifier(row.get("ordId"))


@dataclass(frozen=True, slots=True)
class Trade:
    trade_id: str
    at_ms: int
    quantity: Decimal
    price: Decimal
    fee: Decimal
    pnl: Decimal | None


@dataclass(frozen=True, slots=True)
class Receipt:
    order_id: str
    state: str
    terminal: bool
    cumulative: Decimal
    at_ms: int
    trades: tuple[Trade, ...]


def receipt(order: Order, detail: dict, fills: list[dict], now: int, previous: Decimal) -> Receipt:
    # GET order 的 fillSz 只是最后一笔，而且没有推送的 fillFee。只复用共通的委托核对。
    try:
        update = order_update({**detail, "fillSz": ""}, order)
    except Rejected as exc:
        raise ReceiptCheck("receipt_order") from exc
    if detail.get("uTime") in (None, ""):
        raise ReceiptCheck("receipt_missing_stamp", retry=True)
    stamp = timestamp(detail.get("uTime"))
    if update.cumulative < previous or stamp < order.created_ms:
        raise ReceiptCheck("receipt_regression")
    if stamp > now:
        raise ReceiptCheck("receipt_stamp", retry=stamp - now <= 1000)
    expected = {
        "instId": order.symbol,
        "instType": "SWAP",
        "clOrdId": order.client_id,
        "ordId": update.exchange_id,
        "posSide": "net",
        "side": "buy" if order.side == Side.LONG else "sell",
        "feeCcy": "USDT",
    }
    trades = {}
    for row in objects(fills):
        if any(row.get(key) != value for key, value in expected.items()):
            raise ReceiptCheck("receipt_identity")
        trade = Trade(
            identifier(row.get("tradeId")),
            timestamp(row.get("fillTime")),
            number(row.get("fillSz"), positive=True),
            number(row.get("fillPx"), positive=True),
            number(row.get("fee"), signed=True),
            optional_amount(row, "fillPnl"),
        )
        if trade.at_ms > now:
            raise ReceiptCheck("receipt_fill_time", retry=trade.at_ms - now <= 1000)
        if (
            trade.trade_id == "0"
            or not order.created_ms <= trade.at_ms <= now
            or (order.ioc and order.side * (trade.price - order.price) > 0)
            or (not order.reduce_only and trade.pnl not in (None, 0))
            or trades.setdefault(trade.trade_id, trade) != trade
        ):
            raise ReceiptCheck("receipt_trade")
    detailed = sum(trade.quantity for trade in trades.values())
    if detailed != update.cumulative:
        exc = ReceiptCheck("receipt_total", retry=detailed <= order.quantity)
        # 仅作当轮风险预占证明，绝不能据此落账、推断成交或释放原编号。
        if update.terminal and detailed < update.cumulative and previous == 0:
            exc.reserved_qty = update.cumulative
        raise exc
    return Receipt(
        update.exchange_id,
        detail["state"],
        update.terminal,
        update.cumulative,
        stamp,
        tuple(sorted(trades.values(), key=lambda item: (item.at_ms, item.trade_id))),
    )


@dataclass(frozen=True, slots=True)
class Position:
    net: Decimal
    average: Decimal
    mark: Decimal
    unrealized: Decimal
    at_ms: int
    realized: Decimal | None
    fees: Decimal | None
    funding: Decimal | None
    margin: Decimal | None = None
    notional_usd: Decimal | None = None


def position(rows: list[dict], symbol: str, now: int) -> Position | None:
    """专户只认本会话的逐仓净仓。无记录保留空仓，但不得用空仓替代订单终态。"""
    held = None
    for row in objects(rows):
        net = number(row.get("pos"), signed=True)
        if net == 0:
            continue
        if (
            held is not None
            or row.get("instId") != check_symbol(symbol)
            or row.get("instType") != "SWAP"
            or row.get("mgnMode") != "isolated"
            or row.get("posSide") != "net"
        ):
            raise Rejected("专户存在未认领的仓位或持仓模式不符")
        held = Position(
            net,
            number(row.get("avgPx"), positive=True),
            number(row.get("markPx"), positive=True),
            number(row.get("upl"), signed=True),
            timestamp(row.get("uTime")),
            optional_amount(row, "realizedPnl"),
            optional_amount(row, "fee"),
            optional_amount(row, "fundingFee"),
            number(row["margin"]) if row.get("margin") not in ("", None) else None,
            optional_amount(row, "notionalUsd"),
        )
        if held.at_ms > now:
            raise Rejected("持仓时间异常")
    return held


def protected(
    rows: list[dict], symbol: str, client_id: str, net: Decimal, backup: Decimal, now: int
) -> bool:
    if len(objects(rows)) != 1 or not net:
        return False
    row = rows[0]
    if row.get("algoClOrdId") != client_id:
        return False
    try:
        proof = stop_evidence(row, symbol, row.get("algoId"), now)
    except Rejected:
        return False
    return proof.direction * net < 0 and proof.quantity == abs(net) and proof.trigger == backup
