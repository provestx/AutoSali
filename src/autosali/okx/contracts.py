"""离线比对交易所请求字段与回报。这里只有字典映射，不实现写请求或凭证签名。"""

import re
from dataclasses import dataclass
from decimal import Decimal

from autosali.ledger.types import Fill, Order, Protection, Status
from autosali.models import Side

from .wire import Rejected, check_symbol, number, single, timestamp


def identifier(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch("[A-Za-z0-9]{1,32}", value):
        raise Rejected("交易所标识无效")
    return value


def order_shape(order: Order) -> dict:
    """首仓附带止损仅为离线协议样例。未验证连续性的加仓路径不生成请求样例。"""
    if (
        order.adding
        or order.status != Status.RESERVED
        or order.cancel_required
        or not isinstance(order.side, Side)
        or not order.quantity.is_finite()
        or order.quantity <= 0
    ):
        raise Rejected("委托状态或保护路径未核实")
    if not order.reduce_only and (not order.ioc or not order.signal):
        raise Rejected("新增仓位仅允许有信号的 IOC")
    shape = {
        "instId": check_symbol(order.symbol),
        "clOrdId": identifier(order.client_id),
        "tdMode": "isolated",
        "posSide": "net",
        "side": "buy" if order.side == Side.LONG else "sell",
        "ordType": "ioc" if order.ioc else "market",
        "sz": format(order.quantity, "f"),
        "reduceOnly": order.reduce_only,
    }
    if order.ioc:
        if order.price is None or not order.price.is_finite() or order.price <= 0:
            raise Rejected("缺少有效限价")
        shape["px"] = format(order.price, "f")
    if not order.reduce_only:
        entry = order.signal
        if (
            entry.instrument.symbol != order.symbol
            or entry.side != order.side
            or entry.version != order.version
            or entry.limit != order.price
            or entry.backup <= 0
            or order.side * (entry.limit - entry.backup) <= 0
        ):
            raise Rejected("首仓信号与请求不一致")
        shape["attachAlgoOrds"] = [
            {
                "attachAlgoClOrdId": order.client_id,
                "slTriggerPx": format(entry.backup, "f"),
                "slTriggerPxType": "mark",
                "slOrdPx": "-1",
            }
        ]
    return shape


def receipt_id(payload: dict, order: Order) -> str | None:
    """未同时满足业务成功和逐单成功的响应不能释放预留，后续查询核实。"""
    if not isinstance(payload, dict) or payload.get("code") != "0":
        return None
    row = single(payload.get("data"))
    if row.get("clOrdId") != order.client_id:
        raise Rejected("回执归属不符")
    return identifier(row.get("ordId")) if row.get("sCode") == "0" else None


@dataclass(frozen=True, slots=True)
class Update:
    exchange_id: str
    cumulative: Decimal
    terminal: bool
    fill: Fill | None


def order_update(row: dict, order: Order) -> Update:
    """解码 orders 推送。仅 tradeId 标识的增量成交可入账，累计量只用于对账。"""
    expected = {
        "instType": "SWAP",
        "instId": order.symbol,
        "clOrdId": order.client_id,
        "tdMode": "isolated",
        "posSide": "net",
        "side": "buy" if order.side == Side.LONG else "sell",
        "ordType": "ioc" if order.ioc else "market",
        "reduceOnly": str(order.reduce_only).lower(),
    }
    oid = identifier(row.get("ordId"))
    if (
        any(row.get(k) != v for k, v in expected.items())
        or order.exchange_id
        and oid != order.exchange_id
    ):
        raise Rejected("订单归属、环境模式或方向不符")
    state = row.get("state")
    if state not in ("live", "partially_filled", "filled", "canceled", "mmp_canceled"):
        raise Rejected("无法识别订单状态")
    cumulative = number(row.get("accFillSz"))
    if (
        number(row.get("sz"), positive=True) != order.quantity
        or (order.ioc and number(row.get("px"), positive=True) != order.price)
        or cumulative > order.quantity
        or (state == "filled") != (cumulative == order.quantity)
        or (state == "partially_filled" and cumulative == 0)
        or (state == "live" and cumulative != 0)
    ):
        raise Rejected("累计成交量与委托数量冲突")
    fill = None
    qty = number(row.get("fillSz") or "0")
    if qty > 0:
        if not row.get("tradeId") or row["tradeId"] == "0":
            raise Rejected("成交缺少可去重的编号")
        price = number(row.get("fillPx"), positive=True)
        if order.ioc and order.side * (price - order.price) > 0:
            raise Rejected("实际成交价超出委托限价")
        if row.get("fillFeeCcy") != "USDT" or qty > cumulative:
            raise Rejected("成交费用或增量不符")
        actual_fee = number(row.get("fillFee"), signed=True)
        fill = Fill(
            identifier(row["tradeId"]),
            order.client_id,
            qty,
            price,
            max(Decimal(0), -actual_fee),
            timestamp(row.get("fillTime")),
        )
    return Update(oid, cumulative, state in ("filled", "canceled", "mmp_canceled"), fill)


def stop_evidence(row: dict, symbol: str, expected_algo: str, at: int) -> Protection:
    """只接受策略单查询确认的按张数条件止损。未实测的全平比例不能折算成覆盖。"""
    expected = {
        "instType": "SWAP",
        "instId": check_symbol(symbol),
        "algoId": identifier(expected_algo),
        "state": "live",
        "tdMode": "isolated",
        "posSide": "net",
        "ordType": "conditional",
        "slTriggerPxType": "mark",
        "slOrdPx": "-1",
        "reduceOnly": "true",
    }
    if (
        any(row.get(k) != v for k, v in expected.items())
        or row.get("closeFraction") not in ("", None)
        or row.get("side") not in ("buy", "sell")
        or row.get("tpTriggerPx") not in ("", None)
    ):
        raise Rejected("未证实有效的逐仓、只减仓、标记价条件止损")
    return Protection(
        symbol,
        Side.LONG if row["side"] == "buy" else Side.SHORT,
        number(row.get("slTriggerPx"), positive=True),
        number(row.get("sz"), positive=True),
        "mark",
        True,
        True,
        True,
        expected_algo,
        at,
    )
