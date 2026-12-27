"""构造 REST 回执，包含 IOC 部分成交、重复、撤余及故障。"""

from decimal import Decimal as D

import pytest

from autosali.demo_session_receipts import accepted, position, protected, receipt
from autosali.ledger.types import Order
from autosali.models import Side
from autosali.settings import Rejected

BTC = "BTC-USDT-SWAP"
UID = "sessionOrder1"
COMMON = {
    "instId": BTC,
    "instType": "SWAP",
    "clOrdId": UID,
    "ordId": "80",
    "posSide": "net",
    "side": "buy",
}
ORDER = Order(UID, BTC, Side.LONG, 1, D(100), 900, False, True, D(10), exchange_id="80")
DETAIL = {
    **COMMON,
    "state": "canceled",
    "tdMode": "isolated",
    "reduceOnly": "false",
    "ordType": "ioc",
    "px": "10",
    "accFillSz": "60",
    "sz": "100",
    "uTime": "1000",
    "fillSz": "50",
}
TRADE = {
    **COMMON,
    "tradeId": "12",
    "fillTime": "999",
    "fillSz": "50",
    "fillPx": "9.6",
    "fee": "-0.005",
    "feeCcy": "USDT",
    "fillPnl": "0",
}
EARLY = {**TRADE, "tradeId": "11", "fillSz": "10", "fillTime": "998", "fee": "0.001"}


def test_acknowledgement_not_fill_and_ioc_partial_cancel():
    assert accepted(dict(COMMON, sCode="0"), UID) == "80"
    for change in ({"clOrdId": "unknown"}, {"sCode": "51000"}, {"ordId": ""}):
        with pytest.raises(Rejected):
            accepted({**COMMON, "sCode": "0", **change}, UID)
    r = receipt(ORDER, DETAIL, [TRADE, EARLY, TRADE], 1000, D(10))
    assert r.terminal and r.cumulative == 60 and r.state == "canceled"
    assert [t.trade_id for t in r.trades] == ["11", "12"]
    assert sum(t.fee for t in r.trades) == D("-0.004")


@pytest.mark.parametrize(
    "bad",
    [
        {"tradeId": "0"},
        {"feeCcy": "BTC"},
        {"fillTime": "1001"},
        {"fillTime": "899"},
        {"instId": "ETH-USDT-SWAP"},
        {"side": "sell"},
        {"ordId": "900"},
        {"fillPx": "10.1"},
        {"fillSz": "40"},
        {"fillPnl": "0.01"},
    ],
)
def test_deny_unrelated_trades_or_impossible_evidence(bad):
    with pytest.raises(Rejected):
        receipt(ORDER, DETAIL, [{**TRADE, **bad}, EARLY], 1000, D(0))


def test_require_stable_past_and_consistent_totals():
    for detail, trades, previous in (
        (DETAIL, [TRADE], 0),
        (DETAIL, [TRADE, {**TRADE, "fee": "0"}, EARLY], 0),
        (dict(DETAIL, ordId="81"), [TRADE, EARLY], 0),
        (dict(DETAIL, state="filled"), [TRADE, EARLY], 0),
        (DETAIL, [TRADE, EARLY], 61),
    ):
        with pytest.raises(Rejected):
            receipt(ORDER, detail, trades, 1000, D(previous))


def test_require_confirmed_position_and_effective_attached_stop():
    row = {
        "instType": "SWAP",
        "instId": BTC,
        "mgnMode": "isolated",
        "posSide": "net",
        "avgPx": "9.6",
        "markPx": "9.8",
        "upl": "0.12",
        "pos": "60",
        "uTime": "1000",
    }
    assert position([row], BTC, 1000).unrealized == D("0.12")
    assert position([], BTC, 1000) is None
    for bad in ([row, row], [dict(row, mgnMode="cross")], [dict(row, uTime="1001")]):
        with pytest.raises(Rejected):
            position(bad, BTC, 1000)
    stop = {
        **COMMON,
        "algoId": "90",
        "algoClOrdId": UID,
        "tdMode": "isolated",
        "state": "live",
        "ordType": "conditional",
        "reduceOnly": "true",
        "side": "sell",
        "slTriggerPx": "9.5",
        "slOrdPx": "-1",
        "slTriggerPxType": "mark",
        "sz": "60",
    }
    assert protected([stop], BTC, UID, D(60), D("9.5"), 1000)
    for mismatch in (
        [],
        [stop, stop],
        [dict(stop, algoClOrdId="foreign")],
        [dict(stop, sz="100")],
        [dict(stop, reduceOnly="false")],
        [dict(stop, slTriggerPx="9.6")],
        [dict(stop, side="buy")],
    ):
        assert not protected(mismatch, BTC, UID, D(60), D("9.5"), 1000)
