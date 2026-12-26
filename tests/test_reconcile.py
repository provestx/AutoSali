from decimal import Decimal as D
from unittest.mock import Mock

import pytest

from autosali.cli import parse
from autosali.okx.account import Funds
from autosali.okx.reconcile import Events, Observation, all_pages, positions, snapshot
from autosali.okx.wire import Endpoint, Rejected

BTC = "BTC-USDT-SWAP"


def test_reconcile_buffers_and_detects_mismatch():
    e = Events()
    view = Observation(Funds(D("13.24"), D(10), 100), {}, set(), set(), {}, 110)
    with pytest.raises(Rejected):
        e.report(view)
    e.apply(
        {
            "arg": {"channel": "account"},
            "data": [
                {"details": [{"ccy": "USDT", "eq": "13.24", "availBal": "10", "uTime": "100"}]}
            ],
        },
        110,
    )
    assert not e.report(view)["待核实"]
    view.balance = Funds(D(14), D(10), 101)
    assert e.report(view)["待核实"]
    for _ in range(2):
        e.apply(
            {"arg": {"channel": "orders"}, "data": [{"instId": BTC, "ordId": "5", "tradeId": "6"}]},
            110,
        )
    assert e.report(view)["推送成交缺少明细"] and e.report(view)["推送订单数"] == 1
    view.trades[BTC, "6"] = ("5", D(1), D(100))
    assert not e.report(view)["推送成交缺少明细"] and e.report(view)["待核实"]


def test_reconcile_lookback_and_pagination():
    c = Mock()
    c.server_ms.return_value = 4 * 86400000
    with pytest.raises(Rejected):
        snapshot(c, 1)
    rows = [{"ordId": str(i)} for i in range(100, 0, -1)]
    c.get.side_effect = [rows, [{"ordId": "0"}]]
    assert len(all_pages(c, Endpoint.ORDERS, "ordId")) == 101
    assert c.get.call_args.kwargs["after"] == "1"
    c.get.side_effect = [rows, rows]
    with pytest.raises(Rejected):
        all_pages(c, Endpoint.ORDERS, "ordId")


def test_cross_positions_not_accepted():
    row = {"instId": BTC, "pos": "-2.1", "mgnMode": "isolated", "posSide": "net"}
    assert positions([row]) == {BTC: D("-2.1")}
    with pytest.raises(Rejected):
        positions([dict(row, mgnMode="cross")])


@pytest.mark.parametrize(
    "args",
    [
        ["archive"],
        ["archive", "--all", BTC],
        ["watch", "https://example.invalid"],
        ["preflight", "--key", "never"],
        ["order"],
    ],
)
def test_cli_safety(args):
    with pytest.raises(Rejected):
        parse(args)
