from unittest.mock import Mock

import pytest

from autosali.cli import main
from autosali.control.account import AccountView, read_account
from autosali.okx.wire import DemoKeys, Rejected

KEYS = DemoKeys("555", "fake-id", "fake-secret", "fake-phrase")
BTC = "BTC-USDT-SWAP"


@pytest.mark.parametrize("cmd", ["manage", "survey"])
def test_explicit_demo_required(monkeypatch, cmd):
    monkeypatch.setattr("sys.argv", ["autosali", cmd, "--account"])
    monkeypatch.delenv("AUTOSALI_ENV", raising=False)
    assert main() == 2


def test_age_and_redaction(monkeypatch):
    preflight = Mock()
    preflight.funds.equity = 100
    preflight.funds.available = 80
    preflight.funds.updated_ms = 12
    preflight.catalog.products = {BTC: None}
    monkeypatch.setattr("autosali.control.account.preflight", lambda r: preflight)
    order = {
        "instId": BTC,
        "instType": "SWAP",
        "tdMode": "isolated",
        "posSide": "net",
        "side": "sell",
        "reduceOnly": "true",
        "sz": "10",
        "accFillSz": "3",
        "ordId": "hidden",
    }
    monkeypatch.setattr(
        "autosali.control.account.all_pages", lambda *a, **kw: [] if kw else [order]
    )
    reader = Mock()
    reader.get.return_value = [
        {
            "pos": "7",
            "posSide": "net",
            "mgnMode": "isolated",
            "instType": "SWAP",
            "instId": BTC,
            "avgPx": "10",
            "uid": "sensitive",
        }
    ]
    account = AccountView(KEYS)
    monkeypatch.setattr("autosali.control.account.now_ms", lambda: 100)
    account.latest = read_account(reader)
    view = account.public_view()
    assert view["pendingReview"] and view["orders"][0]["qty"] == "7"
    assert view["positions"][0]["net"] == "7"
    assert all(key not in str(view) for key in ("sensitive", "hidden", "fake-id", "fake-secret"))
    monkeypatch.setattr("autosali.control.account.now_ms", lambda: 30100)
    assert account.public_view() is None
    order["tdMode"] = "cross"
    with pytest.raises(Rejected):
        read_account(reader)
