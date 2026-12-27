import base64
import hmac
import json
from decimal import Decimal as D

import httpx
import pytest

from autosali.cli import main
from autosali.okx.account import funds, preflight, verify_config
from autosali.okx.products import catalog, intersection
from autosali.okx.wire import DemoKeys, Endpoint, Reader, Rejected, iso_utc, now_ms

CONFIG = {
    "type": "1",
    "uid": "21",
    "mainUid": "22",
    "posMode": "net_mode",
    "acctLv": "2",
    "roleType": "0",
    "autoLoan": False,
    "perm": "read_only",
}
DETAIL = {"ccy": "USDT", "eq": "10000.30", "availBal": "8400", "uTime": "100"}
BTC = "BTC-USDT-SWAP"
KEYS = DemoKeys("21", "test-id", "fake-secret", "test-passphrase")


def swap(name="BTC", **updates):
    return {
        "instId": f"{name}-USDT-SWAP",
        "instType": "SWAP",
        "instCategory": "1",
        "ctType": "linear",
        "ctMult": "1",
        "ruleType": "normal",
        "settleCcy": "USDT",
        "state": "live",
        "expTime": "",
        "ctValCcy": name,
        "ctVal": "0.01",
        "lotSz": "0.1",
        "minSz": "0.1",
        "tickSz": "0.01",
        "lever": "100",
        "listTime": "100",
        **updates,
    }


@pytest.mark.parametrize(
    "update",
    [
        {"uid": "31"},
        {"mainUid": "21"},
        {"mainUid": ""},
        {"type": "0"},
        {"type": "2"},
        {"type": None},
        {"perm": "read_only,trade,withdraw"},
        {"perm": "trade"},
        {"perm": "read_only,other"},
        {"acctLv": "1"},
        {"acctLv": "4"},
        {"posMode": "long_short_mode"},
        {"autoLoan": True},
        {"roleType": "1"},
    ],
)
def test_fail_closed(update):
    with pytest.raises(Rejected):
        verify_config({**CONFIG, **update}, "21")


def test_ordinary_demo_account_needs_consistent_type_and_uid():
    main = dict(CONFIG, type="0", mainUid=KEYS.uid)
    assert verify_config(main, KEYS.uid, read_only_key=True) is False
    assert verify_config(dict(main, perm="trade,read_only"), KEYS.uid)
    for update in ({"uid": None}, {"type": "1"}, {"mainUid": "22"}, {"perm": "read_only,withdraw"}):
        with pytest.raises(Rejected):
            verify_config(main | update, KEYS.uid)
    with pytest.raises(Rejected):
        verify_config(dict(main, perm="read_only,trade"), KEYS.uid, read_only_key=True)


def test_demo_asset_details_count_only_usdt_and_reject_ambiguous_exposure():
    passive = dict(DETAIL, ccy="BTC", eq="0.5", availBal="0.500", frozenBal="0", liab="")
    assert funds({"details": [passive, DETAIL], "totalEq": "50000"}, 200) == funds(
        {"details": [DETAIL]}, 200
    )
    for update in (
        {"liab": "1"},
        {"crossLiab": "2"},
        {"eq": "1"},
        {"ordFrozen": "1"},
        {"upl": "2"},
        {"isoEq": "1"},
        {"uTime": "201"},
    ):
        with pytest.raises(Rejected):
            funds({"details": [DETAIL, passive | update]}, 200)
    with pytest.raises(Rejected):
        funds({"details": [passive, DETAIL, passive]}, 200)


def test_idle_demo_assets_use_account_time_and_explicit_exposure_fields_only():
    idle = {
        "ccy": "ETH",
        "eq": "1.2",
        "availBal": "1.19999999999999",
        "frozenBal": "0",
        "ordFrozen": "0",
        "isoEq": "0",
        "uTime": "",
        "upl": "",
        "isoUpl": "",
        "crossLiab": "",
        "liab": "",
    }

    def snapshot(other):
        return funds({"details": [other, DETAIL], "uTime": "195", "totalEq": "999999"}, 200)

    assert snapshot(idle) == snapshot(dict(idle, availBal="")) == funds({"details": [DETAIL]}, 200)
    assert snapshot(dict(idle, eq="", cashBal="1.2")).updated_ms == 100
    for key in (
        "frozenBal",
        "ordFrozen",
        "isoEq",
        "upl",
        "isoUpl",
        "stgyEq",
        "fixedBal",
        "liab",
        "isoLiab",
        "crossLiab",
        "uplLiab",
        "interest",
    ):
        with pytest.raises(Rejected):
            snapshot(dict(idle, **{key: "0.01"}))
    for change in (
        {"eq": "-1"},
        {"uTime": "201"},
        {"ordFrozen": ""},
        {"liab": False},
        {"isoUpl": "NaN"},
    ):
        with pytest.raises(Rejected):
            snapshot(idle | change)
    with pytest.raises(Rejected):
        funds({"details": [idle, DETAIL]}, 200)


def test_balance_currency_equity():
    assert verify_config({**CONFIG, "perm": "read_only,trade"}, "21")
    snapshot = funds({"totalEq": "22222", "details": [DETAIL]}, 200)
    assert snapshot.equity == D("10000.30") and snapshot.available == 8400
    for details in (
        [],
        [DETAIL, DETAIL],
        [DETAIL, {"ccy": "BTC"}],
        [dict(DETAIL, eq="NaN")],
        [dict(DETAIL, eq="0")],
        [dict(DETAIL, availBal="-1")],
        [dict(DETAIL, uTime="201")],
        [dict(DETAIL, liab="1")],
    ):
        with pytest.raises(Rejected):
            funds({"details": details}, 200)


def test_intersection():
    p = catalog([swap(), swap("ETH"), swap("SOL"), swap("A"), swap("B", state="suspend")], 200)
    a = catalog([swap(lever="80"), swap("ETH", tickSz="1"), swap("SOL"), swap("C")], 200)
    r = intersection(p, a, {"SOL-USDT-SWAP"})
    assert list(r.products) == [BTC] and r.products[BTC].max_leverage == 80
    assert len(r.excluded) == 5
    assert "公告" in r.excluded["SOL-USDT-SWAP"]


def test_preflight_read_only_batch_and_raw_signature():
    batches = []
    symbols = [swap(str(i)) for i in range(24)]

    def send(request):
        assert request.url.host == "openapi.okx.com" and request.method == "GET"
        assert request.headers["x-simulated-trading"] == "1" and not request.content
        assert "authorization" not in request.headers
        path = request.url.path.removeprefix("/api/v5/")
        api = Endpoint(path)
        if api.private:
            h = request.headers
            stamp = h["OK-ACCESS-TIMESTAMP"]
            assert stamp.endswith("Z") and len(stamp) == 24
            payload = stamp.encode() + b"GET" + request.url.raw_path
            expected = base64.b64encode(hmac.digest(b"fake-secret", payload, "sha256")).decode()
            assert h["OK-ACCESS-SIGN"] == expected
        else:
            assert not any(k.startswith("ok-access") for k in request.headers)
        match api:
            case Endpoint.TIME:
                data = [{"ts": str(now_ms())}]
            case Endpoint.CONFIG:
                data = [CONFIG]
            case Endpoint.PRODUCTS | Endpoint.PUBLIC:
                data = symbols
            case Endpoint.LEVERAGE:
                ids = request.url.params["instId"].split(",")
                batches.append(len(ids))
                data = [
                    {"instId": s, "mgnMode": "isolated", "posSide": "net", "lever": "1"}
                    for s in ids[1:]
                ]
            case Endpoint.BALANCE:
                assert not request.url.query
                data = [{"details": [DETAIL]}]
            case _:
                data = []
        return httpx.Response(200, json={"code": "0", "data": data})

    with httpx.Client(transport=httpx.MockTransport(send), auth=("ignored", "ignored")) as client:
        result = preflight(Reader(client, KEYS))
    assert batches == [20, 4] and len(result.catalog.products) == 22 and not result.pending_review
    assert not result.trade_permission and result.summary()["下单"] == "禁止"
    assert "10000" not in json.dumps(result.summary()) and "fake-secret" not in repr(KEYS)


def test_wrong_time_or_endpoint_no_signature():
    def send(req):
        assert req.url.path.endswith("/time") and "OK-ACCESS-KEY" not in req.headers
        return httpx.Response(200, json={"code": "0", "data": [{"ts": "123"}]})

    with httpx.Client(transport=httpx.MockTransport(send)) as c:
        reader = Reader(c, KEYS)
        with pytest.raises(Rejected):
            reader.sync()
        with pytest.raises(Rejected):
            reader.get(Endpoint.CONFIG)
        with pytest.raises(Rejected):
            reader.get("trade/order")
    assert iso_utc(1597026383085) == "2020-08-10T02:26:23.085Z"


def test_no_secrets_output(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["autosali", "preflight"])
    monkeypatch.setenv("AUTOSALI_ENV", "demo")
    monkeypatch.setenv("AUTOSALI_DEMO_KEY", "sensitive")
    monkeypatch.delenv("AUTOSALI_DEMO_SECRET", raising=False)
    assert main() == 2
    assert "sensitive" not in capsys.readouterr().err


def test_pre_market_and_ambiguous_metadata():
    assert (
        "特殊" in catalog([swap(), swap("A", ruleType="pre_market")], 200).excluded["A-USDT-SWAP"]
    )
    with pytest.raises(Rejected, match="重复"):
        catalog([swap(), swap(state="suspend")], 200)
