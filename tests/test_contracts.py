from decimal import Decimal as D

import pytest

from autosali.ledger.types import Entry, Order, Status
from autosali.models import Instrument, Side
from autosali.okx.contracts import order_shape, order_update, receipt_id, stop_evidence
from autosali.okx.wire import Rejected
from autosali.risk.portfolio import Terms

BTC = "BTC-USDT-SWAP"
OID = "88"
AT = 1795503600000


def opening(side):
    product = Instrument(BTC, D(1), D(1), D(1), D(".1"), D(10), 1)
    terms = Terms(D(10000), D(10000), D(100), D(0), D(0), D(1), {1: D(0)})
    entry = Entry(product, side, 1, AT, D(100), D(100), D(100 - 2 * side), D(100 - 4 * side), terms)
    return Order("LOCAL1", BTC, side, 1, D(100), AT, False, True, D(100), signal=entry)


@pytest.mark.parametrize("side", [Side.LONG, Side.SHORT])
def test_contracts(side):
    order = opening(side)
    shape = order_shape(order)
    assert shape["tdMode"] == "isolated" and shape["posSide"] == "net"
    assert shape["ordType"] == "ioc" and not shape["reduceOnly"]
    assert shape["attachAlgoOrds"][0]["slTriggerPxType"] == "mark"
    assert (
        receipt_id(
            {"code": "0", "data": [{"clOrdId": "LOCAL1", "sCode": "1", "ordId": OID}]}, order
        )
        is None
    )
    assert (
        receipt_id(
            {"code": "0", "data": [{"clOrdId": "LOCAL1", "sCode": "0", "ordId": OID}]}, order
        )
        == OID
    )
    assert receipt_id({"code": "50004"}, order) is None
    order.exchange_id = OID
    order.status = Status.ACCEPTED
    with pytest.raises(Rejected):
        order_shape(order)
    row = {
        **shape,
        "ordId": OID,
        "state": "canceled",
        "instType": "SWAP",
        "reduceOnly": "false",
        "accFillSz": "60",
        "tradeId": "123",
        "fillSz": "10",
        "fillPx": "100",
        "fillFee": "-0.01",
        "fillFeeCcy": "USDT",
        "fillTime": str(AT),
    }
    event = order_update(row, order)
    assert event.cumulative == 60 and event.fill.quantity == 10 and event.fill.fee == D(".01")
    assert event.terminal
    assert order_update(dict(row, tradeId="", fillSz="0"), order).fill is None
    for update in (
        {"state": "filled"},
        {"clOrdId": "UNMANAGED"},
        {"instId": "ETH-USDT-SWAP"},
        {"reduceOnly": "true"},
        {"ordId": "8"},
        {"tdMode": "cross"},
        {"fillFeeCcy": "BTC"},
    ):
        with pytest.raises(Rejected):
            order_update({**row, **update}, order)


def test_exit_and_proof():
    order = Order("LOCAL2", BTC, Side.SHORT, 1, D(60), AT, True, False, None)
    shape = order_shape(order)
    assert "px" not in shape and shape["reduceOnly"] and shape["ordType"] == "market"
    assert "attachAlgoOrds" not in shape and shape["side"] == "sell"
    row = {
        **shape,
        "instType": "SWAP",
        "algoId": OID,
        "ordType": "conditional",
        "slTriggerPx": "97",
        "state": "live",
        "reduceOnly": "true",
        "slOrdPx": "-1",
        "slTriggerPxType": "mark",
    }
    p = stop_evidence(row, BTC, OID, AT)
    assert p.active and p.quantity == 60 and p.direction == Side.SHORT and p.trigger == 97
    for mismatch in (
        {"closeFraction": "1"},
        {"state": "pause"},
        {"slTriggerPxType": "last"},
        {"slOrdPx": "96.9"},
        {"reduceOnly": "false"},
        {"algoId": "123"},
    ):
        with pytest.raises(Rejected):
            stop_evidence({**row, **mismatch}, BTC, OID, AT)
