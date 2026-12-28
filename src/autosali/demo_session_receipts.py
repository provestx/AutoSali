"""核对模拟盘 REST 回执。累计量、逐笔成交、实际净仓和保护分别取证。"""

from dataclasses import dataclass
from decimal import Decimal

from .ledger.types import Order
from .models import Side
from .okx.contracts import identifier, order_update, stop_evidence
from .okx.wire import Rejected, check_symbol, number, objects, timestamp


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
    update = order_update({**detail, "fillSz": ""}, order)
    stamp = timestamp(detail.get("uTime"))
    if update.cumulative < previous or stamp > now or stamp < order.created_ms:
        raise Rejected("委托时间或累计成交量异常")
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
            raise Rejected("成交与当前委托或费用币种不符")
        trade = Trade(
            identifier(row.get("tradeId")),
            timestamp(row.get("fillTime")),
            number(row.get("fillSz"), positive=True),
            number(row.get("fillPx"), positive=True),
            number(row.get("fee"), signed=True),
            optional_amount(row, "fillPnl"),
        )
        if (
            trade.trade_id == "0"
            or not order.created_ms <= trade.at_ms <= now
            or (order.ioc and order.side * (trade.price - order.price) > 0)
            or (not order.reduce_only and trade.pnl not in (None, 0))
            or trades.setdefault(trade.trade_id, trade) != trade
        ):
            raise Rejected("逐笔成交的标识、时间、价格或盈亏冲突")
    if sum(trade.quantity for trade in trades.values()) != update.cumulative:
        raise Rejected("成交明细与累计成交尚未对齐")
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
