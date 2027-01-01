"""只用内存传输和内存钥匙串，覆盖后台会话使用的同一个入口。"""

import base64
import hmac
import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from functools import partial
from unittest.mock import Mock

import httpx
import pytest
from test_account import BTC, CONFIG, DETAIL, KEYS, swap
from test_contracts import opening

from autosali import demo_vault, vault
from autosali.ledger.types import Order
from autosali.models import Side
from autosali.okx.contracts import order_shape
from autosali.okx.demo import DemoAPI, DemoError, DemoKeys, resolve_main
from autosali.okx.wire import DemoLookup, Rejected, now_ms

ENTRY = order_shape(opening(Side.LONG))
CLIENT = ENTRY["clOrdId"]
ACK = {"clOrdId": CLIENT, "ordId": "82", "sCode": "0"}
POSITION = {
    "instType": "SWAP",
    "instId": BTC,
    "posSide": "net",
    "mgnMode": "isolated",
    "pos": "60",
    "avgPx": "99",
    "upl": "1",
}
ORDER = {
    **ENTRY,
    "instType": "SWAP",
    "ordId": "82",
    "reduceOnly": "false",
    "state": "canceled",
    "accFillSz": "60",
    "uTime": "1000",
}
FILL = {
    "instType": "SWAP",
    "instId": BTC,
    "clOrdId": CLIENT,
    "ordId": "82",
    "billId": "100",
    "tradeId": "41",
    "posSide": "net",
    "side": "buy",
    "fee": "-0.001",
    "feeCcy": "USDT",
    "fillPnl": "0",
    "fillPx": "99",
    "fillSz": "60",
    "fillTime": "999",
}


def record(item):
    assert item["source"] == "fixture" and type(item["observedAt"]) is int
    assert item["observedAt"] > 0
    return {k: v for k, v in item.items() if k not in ("source", "observedAt")}


def response(rows=None, code="0", status=200, **fields):
    return httpx.Response(status, json={"code": code, "data": rows, **fields})


class Exchange:
    def __init__(self):
        self.paths = []
        self.posts = []
        self.data = {
            "account/config": [dict(CONFIG, perm="read_only,trade")],
            "account/balance": [{"details": [DETAIL]}],
            "public/instruments": [swap()],
            "account/instruments": [swap()],
            "account/leverage-info": [
                {"instId": BTC, "mgnMode": "isolated", "posSide": "net", "lever": "2"}
            ],
            "account/positions": [],
            "trade/orders-pending": [],
            "trade/orders-algo-pending": [],
            "trade/fills": [FILL, FILL],
            "trade/order": [ORDER],
        }
        self.post = lambda request: response([ACK])
        self.transport = httpx.MockTransport(self.send)

    def send(self, request):
        assert request.url.scheme == "https" and request.url.host == "openapi.okx.com"
        assert request.url.path.startswith("/api/v5/")
        assert request.headers.get_list("x-simulated-trading") == ["1"]
        assert "cookie" not in request.headers and "authorization" not in request.headers
        path = request.url.path.removeprefix("/api/v5/")
        self.paths.append(path)
        if path.startswith("public/"):
            assert not any(key.startswith("ok-access") for key in request.headers)
            if path == "public/time" and path not in self.data:
                return response([{"ts": str(now_ms())}])
        else:
            headers = request.headers
            assert headers["OK-ACCESS-KEY"] == KEYS.key
            assert headers["OK-ACCESS-PASSPHRASE"] == KEYS.passphrase
            stamp = headers["OK-ACCESS-TIMESTAMP"]
            assert len(stamp) == 24 and stamp.endswith("Z")
            payload = (stamp + request.method).encode() + request.url.raw_path + request.content
            expected = base64.b64encode(hmac.digest(KEYS.secret.encode(), payload, "sha256"))
            assert headers["OK-ACCESS-SIGN"] == expected.decode()
        if request.method == "POST":
            assert path in ("trade/order", "trade/cancel-order")
            assert request.headers["Content-Type"] == "application/json"
            assert not request.url.query
            self.posts.append((path, json.loads(request.content)))
            return self.post(request)
        assert request.method == "GET" and not request.content
        item = self.data[path]
        if callable(item):
            return item(request)
        return response(item)

    def api(self):
        return DemoAPI(KEYS, transport=self.transport)


@pytest.fixture
def exchange(monkeypatch):
    def disallow_network(*args, **kwargs):
        pytest.fail("模拟交易测试禁止访问网络")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", disallow_network)
    return Exchange()


def test_default_pause_verify_and_manual_start(exchange):
    with exchange.api() as api:
        with pytest.raises(DemoError, match="启动"):
            api.place(ENTRY)
        assert not exchange.paths
        summary = api.verify()
        assert summary["environment"] == "demo" and summary["trade_permission"] is True
        assert exchange.paths == ["public/time"] * 3 + ["account/config", "account/balance"]
        assert all(item not in str(summary) for item in (KEYS.key, KEYS.secret, KEYS.passphrase))
        with pytest.raises(DemoError, match="启动"):
            api.place(ENTRY)
        api.start()
        assert record(api.place(ENTRY)) == ACK
        assert record(api.order(BTC, CLIENT)) == {
            k: v for k, v in ORDER.items() if k != "attachAlgoOrds"
        }
        assert [record(r) for r in api.fills(BTC, "82")] == [
            {k: v for k, v in FILL.items() if k != "billId"}
        ]
        exchange.data["account/positions"] = [POSITION]
        assert [record(r) for r in api.positions()] == [POSITION]
        assert [record(r) for r in api.positions(BTC)] == [POSITION]
        assert record(api.balance()) == {"details": [DETAIL]}
        api.pause()
        with pytest.raises(DemoError, match="启动"):
            api.cancel(BTC, CLIENT)
        assert api.order(BTC, CLIENT)["state"] == "canceled"
    with pytest.raises(DemoError, match="关闭"):
        api.start()
    assert exchange.posts == [("trade/order", ENTRY)]


@pytest.mark.parametrize(
    "name",
    ["AUTOSALI_ENV", "AUTOOKX_ENV", "AUTOSALI_LIVE_KEY", "AUTOOKX_BASE_URL", "AUTOSALI_WS_URL"],
)
def test_defend_environment_before_each_request(exchange, monkeypatch, name):
    with exchange.api() as api:
        api.start()
        monkeypatch.setenv(name, "live")
        with pytest.raises(DemoError) as error:
            api.place(ENTRY)
        assert error.value.kind == "environment"
        monkeypatch.delenv(name)
        with pytest.raises(DemoError, match="启动"):
            api.place(ENTRY)
        with pytest.raises(Rejected):
            KEYS.signature("stamp", b"/api/v5/asset/withdrawal", body=b"{}")
        assert not exchange.posts


@pytest.mark.parametrize(
    "overrides",
    [
        {"uid": "987"},
        {"mainUid": KEYS.uid},
        {"type": "0"},
        {"perm": "read_only"},
        {"perm": "read_only,trade,withdraw"},
        {"perm": "read_only,trade,extension"},
        {"perm": "trade"},
        {"acctLv": "1"},
        {"posMode": "long_short_mode"},
        {"roleType": "1"},
        {"autoLoan": True},
    ],
)
def test_identity_rechecked_and_failure_disarms(exchange, overrides):
    with exchange.api() as api:
        api.start()
        config = exchange.data["account/config"][0]
        exchange.data["account/config"] = [{**config, **overrides}]
        with pytest.raises(DemoError) as e:
            api.place(ENTRY)
        assert e.value.kind in ("account", "permission")
        exchange.data["account/config"] = [config]
        with pytest.raises(DemoError, match="启动"):
            api.place(ENTRY)
        assert not exchange.posts


@pytest.mark.parametrize(
    ("code", "status", "kind"),
    [
        ("50101", 401, "environment"),
        ("50102", 401, "clock"),
        ("50105", 401, "authentication"),
        ("50110", 401, "ip"),
        ("50011", 200, "rate_limit"),
        ("50120", 200, "permission"),
        ("50004", 400, "timeout"),
        ("50026", 500, "network"),
        ("51290", 200, "network"),
        ("51054", 200, "timeout"),
        ("51054", 500, "timeout"),
        ("50046", 200, "network"),
        ("50040", 200, "rate_limit"),
        ("50019", 200, "account"),
        ("51024", 200, "account"),
        ("50022", 503, "account"),
    ],
)
def test_error_translation_and_no_fallback(exchange, code, status, kind):
    exchange.data["account/config"] = lambda _: response([], code, status, msg=KEYS.secret)
    with exchange.api() as api, pytest.raises(DemoError) as error:
        api.start()
    assert (error.value.kind, error.value.code, error.value.unknown) == (kind, code, False)
    assert KEYS.secret not in repr(error.value)
    assert exchange.paths == ["public/time"] * 3 + ["account/config"]


@pytest.mark.parametrize("field", ["uid", "key", "secret", "passphrase"])
def test_malformed_credentials_rejected(field):
    values = {"uid": "11", "key": "dummy", "secret": "dummy", "passphrase": "dummy"}
    values[field] = None
    with pytest.raises(Rejected):
        DemoKeys(**values)


def test_clock_and_redirect(exchange):
    exchange.data["public/time"] = [{"ts": "1"}]
    with exchange.api() as api, pytest.raises(DemoError) as error:
        api.start()
    assert error.value.kind == "clock" and exchange.paths == ["public/time"]
    del exchange.data["public/time"]
    exchange.data["account/config"] = lambda _: httpx.Response(
        307, headers={"location": "https://example.invalid/"}
    )
    with exchange.api() as api, pytest.raises(DemoError) as error:
        api.start()
    assert error.value.kind == "redirect"
    assert exchange.paths == ["public/time"] * 4 + ["account/config"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"instId": "BTC-USD-SWAP"},
        {"instId": "BTC-USDT-SWAP?x=0"},
        {"clOrdId": "a" * 33},
        {"clOrdId": "a/b"},
        {"tdMode": "cross"},
        {"posSide": "long"},
        {"side": "hold"},
        {"sz": "NaN"},
        {"sz": "0"},
        {"px": "-1"},
        {"ordType": "market"},
        {"ordType": "limit"},
        {"reduceOnly": "false"},
        {"attachAlgoOrds": []},
        {"attachAlgoOrds": [dict(ENTRY["attachAlgoOrds"][0], slTriggerPx="101")]},
        {"attachAlgoOrds": [dict(ENTRY["attachAlgoOrds"][0], slTriggerPxType="last")]},
        {"attachAlgoOrds": [dict(ENTRY["attachAlgoOrds"][0], attachAlgoClOrdId="Foreign")]},
        {"attachAlgoOrds": [dict(ENTRY["attachAlgoOrds"][0], tpOrdPx="-1")]},
        {"x-simulated-trading": "0"},
        {"url": "https://example.invalid/"},
        {"lever": "3"},
    ],
)
def test_strict_write_shape(exchange, overrides):
    with exchange.api() as api:
        api.start()
        before = len(exchange.paths)
        with pytest.raises(DemoError):
            api.place({**ENTRY, **overrides})
        assert len(exchange.paths) == before and not exchange.posts


@pytest.mark.parametrize(
    "path,rows",
    [
        ("account/balance", [{"details": [dict(DETAIL, ccy="BTC")]}]),
        ("account/instruments", [swap(lotSz="0.05")]),
        ("public/instruments", [swap(state="suspend")]),
        (
            "account/leverage-info",
            [{"instId": BTC, "posSide": "net", "mgnMode": "cross", "lever": "2"}],
        ),
        ("account/positions", [POSITION]),
        ("trade/orders-pending", [dict(ORDER, state="live", accFillSz="0")]),
        ("trade/orders-algo-pending", [dict(POSITION, algoId="888")]),
    ],
)
def test_changed_market_or_account_blocks_entry(exchange, path, rows):
    with exchange.api() as api:
        api.start()
        exchange.data[path] = rows
        with pytest.raises(DemoError):
            api.place(ENTRY)
        assert not exchange.posts


@pytest.mark.parametrize("side", [Side.SHORT, Side.LONG])
def test_ioc_and_reduce_only_market_exit(exchange, side):
    entry = order_shape(opening(side))
    exit = order_shape(Order("Exit1", BTC, Side(-side), 1, Decimal(60), 900, True, False, None))
    with exchange.api() as api:
        api.start()
        assert record(api.place(entry)) == ACK
        with pytest.raises(DemoError):
            api.place(exit)
        exchange.data["account/positions"] = [dict(POSITION, pos=str(60 * side))]
        for bad in [dict(exit, sz="61"), dict(exit, side=entry["side"])]:
            with pytest.raises(DemoError):
                api.place(bad)
        expected = dict(ACK, clOrdId="Exit1", ordId="83")
        exchange.post = lambda _: response([expected])
        assert record(api.place(exit)) == expected
        assert exchange.posts == [("trade/order", entry), ("trade/order", exit)]


def test_cancel_scoped_to_owned_order_and_not_a_terminal_ack(exchange):
    with exchange.api() as api:
        api.start()
        with pytest.raises(DemoError):
            api.cancel(BTC, CLIENT)
        api.place(ENTRY)
        with pytest.raises(DemoError):
            api.cancel(BTC, CLIENT)  # 已撤余的订单不能再撤。
        exchange.data["trade/order"] = [dict(ORDER, state="partially_filled")]
        assert record(api.cancel(BTC, CLIENT)) == ACK
        assert api.order(BTC, CLIENT)["state"] == "partially_filled"
        with pytest.raises(DemoError, match="已请求撤单"):
            api.cancel(BTC, CLIENT)
        assert exchange.posts == [
            ("trade/order", ENTRY),
            ("trade/cancel-order", {"instId": BTC, "clOrdId": CLIENT, "ordId": "82"}),
        ]


def test_two_workers_one_post(exchange):
    def submit(_):
        try:
            api.place(ENTRY)
            return "accepted"
        except DemoError as exc:
            return exc.kind

    with exchange.api() as api, ThreadPoolExecutor(max_workers=2) as pool:
        api.start()
        assert sorted(pool.map(submit, range(2))) == ["accepted", "duplicate"]
        assert len(exchange.posts) == 1


@pytest.mark.parametrize(
    ("case", "kind"),
    [
        ("http_timeout", "timeout"),
        ("reset", "network"),
        ("code_timeout", "timeout"),
        ("detail_timeout", "timeout"),
        ("clash", "duplicate"),
        ("invalid", "protocol"),
        ("wrong_id", "protocol"),
        ("empty", "protocol"),
        ("server", "network"),
    ],
)
def test_unknown_queries_order_fills_and_exposure_without_resubmitting(exchange, case, kind):
    def post(_):
        exchange.data["account/positions"] = [POSITION]
        if case == "http_timeout":
            raise httpx.ReadTimeout(KEYS.secret)
        if case == "reset":
            raise httpx.ReadError(KEYS.secret)
        return {
            "code_timeout": response([], "50004", 400, msg=KEYS.secret),
            "detail_timeout": response([dict(ACK, sCode="50004")], "1"),
            "clash": response([dict(ACK, sCode="51016")], "1"),
            "invalid": httpx.Response(200, text=KEYS.secret),
            "wrong_id": response([dict(ACK, clOrdId="other")]),
            "empty": response([]),
            "server": httpx.Response(503),
        }[case]

    exchange.post = post
    with exchange.api() as api:
        api.start()
        with pytest.raises(DemoError) as caught:
            api.place(ENTRY)
        error = caught.value
        assert error.unknown and error.kind == kind and KEYS.secret not in repr(error)
        assert record(error.evidence.order) == {
            k: v for k, v in ORDER.items() if k != "attachAlgoOrds"
        }
        assert [record(r) for r in error.evidence.fills] == [
            {k: v for k, v in FILL.items() if k != "billId"}
        ]
        assert [record(r) for r in error.evidence.positions] == [POSITION]
        assert error.evidence.open_orders == error.evidence.stops == []
        with pytest.raises(DemoError, match="禁止重复"):
            api.place(ENTRY)
        with pytest.raises(DemoError, match="未核实"):
            api.place(
                {
                    **ENTRY,
                    "clOrdId": "Second",
                    "attachAlgoOrds": [
                        dict(ENTRY["attachAlgoOrds"][0], attachAlgoClOrdId="Second")
                    ],
                }
            )
        assert len(exchange.posts) == 1


def test_not_found_is_not_zero_fill_and_cancel_timeout_not_canceled(exchange):
    with exchange.api() as api:
        api.start()
        api.place(ENTRY)
        exchange.data["trade/order"] = [dict(ORDER, state="partially_filled")]

        def post(_):
            exchange.data["trade/order"] = lambda _: response([], "51603", 200)
            return response([], "50004", 400)

        exchange.post = post
        with pytest.raises(DemoError) as error:
            api.cancel(BTC, CLIENT)
        assert error.value.unknown and error.value.evidence.order is None
        assert [record(r) for r in error.value.evidence.fills] == [
            {k: v for k, v in FILL.items() if k != "billId"}
        ]
        with pytest.raises(DemoError):
            api.cancel(BTC, CLIENT)
        assert len(exchange.posts) == 2


@pytest.mark.parametrize(
    ("result", "kind", "unknown"),
    [
        (response([], "50101", 401), "environment", False),
        (response([dict(ACK, sCode="51008", sMsg=KEYS.secret)], "1"), "rejected", False),
        (response([dict(ACK, sCode="50011")]), "rate_limit", False),
        (httpx.Response(307, headers={"location": "https://example.invalid/"}), "redirect", True),
    ],
)
def test_post_rejection_and_redirect_are_never_retried(exchange, result, kind, unknown):
    exchange.post = lambda _: result
    with exchange.api() as api:
        api.start()
        with pytest.raises(DemoError) as error:
            api.place(ENTRY)
        assert (error.value.kind, error.value.unknown) == (kind, unknown)
        assert KEYS.secret not in str(error.value)
        assert exchange.paths[-1] == "trade/order"
        with pytest.raises(DemoError):
            api.place(ENTRY)
        assert len(exchange.posts) == 1


def test_duplicate_conflicting_and_paginated_fills(exchange):
    first = [dict(FILL, billId=str(i), tradeId=str(i)) for i in range(102, 2, -1)]

    def page(request):
        query = request.url.params
        assert query["instId"] == BTC and query["ordId"] == "82" and query["limit"] == "100"
        if "after" in query:
            assert query["after"] == "3"
            return response([first[-1], dict(FILL, tradeId="2", billId="2")])
        return response(first)

    with exchange.api() as api:
        exchange.data["trade/fills"] = page
        assert len(api.fills(BTC, "82")) == 101
        for bad in [
            {"billId": "99", "fee": "0.02"},
            {"ordId": "7"},
            {"feeCcy": "BTC"},
            {"fillTime": ""},
            {"instId": "ETH-USDT-SWAP"},
            {"fillSz": "0"},
            {"tradeId": "0"},
        ]:
            exchange.data["trade/fills"] = [FILL, {**FILL, "billId": "99", **bad}]
            with pytest.raises(DemoError):
                api.fills(BTC, "82")


@pytest.fixture
def keychain(exchange, monkeypatch):
    items = {(vault.SERVICE, vault.SLOT): "existing"}
    store = Mock()
    store.get_password.side_effect = lambda service, slot: items.get((service, slot))
    store.set_password.side_effect = lambda service, slot, value: items.update(
        {(service, slot): value}
    )
    store.delete_password.side_effect = lambda service, slot: items.pop((service, slot))
    monkeypatch.setattr(demo_vault, "keychain", lambda: store)
    monkeypatch.setattr(
        demo_vault, "resolve_main", partial(resolve_main, transport=exchange.transport)
    )
    monkeypatch.setattr(demo_vault, "DemoAPI", partial(DemoAPI, transport=exchange.transport))
    return items, store


MAIN = dict(CONFIG, type="0", mainUid=KEYS.uid, perm="read_only,trade")
LOOKUP = DemoLookup(KEYS.key, KEYS.secret, KEYS.passphrase)


def test_lookup_is_read_only_then_bind_and_reverify_before_saving(exchange, keychain):
    exchange.data["account/config"] = [MAIN]
    passive = dict(DETAIL, ccy="ETH", eq="3", availBal="3", frozenBal="0")
    exchange.data["account/balance"] = [{"totalEq": "90000", "details": [passive, DETAIL]}]
    with pytest.raises(Rejected):
        LOOKUP.signature("stamp", b"/api/v5/trade/order")
    with pytest.raises(DemoError):
        DemoAPI(LOOKUP, transport=exchange.transport)
    summary = demo_vault.save(LOOKUP)
    assert exchange.paths == [
        *(["public/time"] * 3),
        "account/config",
        *(["public/time"] * 3),
        "account/config",
        "account/balance",
    ]
    assert "uid" not in summary and demo_vault.load() == KEYS
    with exchange.api() as api:
        assert record(api.balance()) == {"details": [DETAIL]}
    exchange.data["account/config"] = [dict(MAIN, uid="23", mainUid="23")]
    with pytest.raises(DemoError):
        demo_vault.verify()
    assert demo_vault.load() == KEYS and not exchange.posts


@pytest.mark.parametrize(
    "overrides",
    [
        {"type": "1", "mainUid": "22"},
        {"uid": "99"},
        {"uid": None, "mainUid": None},
        {"type": "2"},
        {"perm": "read_only"},
        {"perm": "trade"},
        {"perm": "read_only,trade,withdraw"},
    ],
)
def test_lookup_never_binds_unverified_or_subaccount_identity(exchange, keychain, overrides):
    exchange.data["account/config"] = [MAIN | overrides]
    with pytest.raises(DemoError):
        demo_vault.save(LOOKUP)
    assert not keychain[1].set_password.called and not exchange.posts
    assert exchange.paths == ["public/time"] * 3 + ["account/config"]


def test_lookup_rejects_conflicting_environment_and_identity_change(exchange, keychain):
    def wrong_environment(_):
        result = response([MAIN])
        result.headers["x-simulated-trading"] = "0"
        return result

    exchange.data["account/config"] = wrong_environment
    for keys in (LOOKUP, KEYS):
        with pytest.raises(DemoError) as error:
            demo_vault.save(keys)
        assert error.value.kind == "environment"
    values = iter([MAIN, dict(MAIN, uid="23", mainUid="23")])
    exchange.data["account/config"] = lambda _: response([next(values)])
    with pytest.raises(DemoError) as error:
        demo_vault.save(LOOKUP)
    assert error.value.kind == "account"
    assert not keychain[1].set_password.called and not exchange.posts


def test_separate_keychain_verify_before_replacing_and_delete(exchange, keychain, capsys):
    items, store = keychain
    assert not demo_vault.configured()
    with pytest.raises(DemoError, match="配置"):
        demo_vault.load()
    summary = demo_vault.save(KEYS)
    assert summary["trade_permission"] is True and demo_vault.configured()
    assert demo_vault.load() == KEYS and demo_vault.verify()["verified"]
    exchange.data["account/config"] = [CONFIG]
    with pytest.raises(DemoError):
        demo_vault.save(KEYS)
    assert store.set_password.call_count == 1 and demo_vault.load() == KEYS
    demo_vault.delete()
    demo_vault.delete()
    assert not demo_vault.configured()
    assert items == {(vault.SERVICE, vault.SLOT): "existing"}
    assert capsys.readouterr() == ("", "") and not exchange.posts


def test_inaccessible_and_damaged_keychain_never_discloses_or_falls_back(keychain, monkeypatch):
    items, store = keychain
    monkeypatch.setenv("AUTOSALI_DEMO_KEY", "ignored")
    items[demo_vault.SERVICE, demo_vault.SLOT] = KEYS.secret
    with pytest.raises(DemoError) as error:
        demo_vault.load()
    assert error.value.kind == "keychain" and KEYS.secret not in str(error.value)
    store.get_password.side_effect = RuntimeError(KEYS.secret)
    for op in (demo_vault.configured, demo_vault.load, demo_vault.delete):
        with pytest.raises(DemoError) as error:
            op()
        assert error.value.kind == "keychain" and KEYS.secret not in repr(error.value)
    store.delete_password.assert_not_called()
    store.set_password.assert_not_called()


def test_legacy_reader_recognizes_http_errors(exchange):
    from autosali.okx.wire import Endpoint, Reader

    with httpx.Client(transport=exchange.transport) as client:
        reader = Reader(client, KEYS, read_only_key=True)
        reader.sync()
        for status, code, message in ((401, "50101", "模拟环境"), (400, "50004", "待核实")):
            exchange.data["account/config"] = lambda _, code=code, status=status: response(
                [], code, status
            )
            with pytest.raises(Rejected, match=message):
                reader.get(Endpoint.CONFIG)
        assert not exchange.posts


@pytest.mark.parametrize("path", ["account/config", "trade/orders-algo-pending"])
def test_pause_during_verification_or_pre_send_checks(exchange, path):
    from threading import Event

    reached, resume = Event(), Event()
    with exchange.api() as api, ThreadPoolExecutor(max_workers=2) as pool:
        original = exchange.data[path]

        def hold(_):
            reached.set()
            assert resume.wait(5)
            return response(original)

        exchange.data[path] = hold
        if path == "account/config":
            attempt = pool.submit(api.start)
        else:
            api.start()
            attempt = pool.submit(api.place, ENTRY)
        try:
            assert reached.wait(5)
            pool.submit(api.pause).result(timeout=2)
        finally:
            resume.set()
        with pytest.raises(DemoError) as error:
            attempt.result(timeout=5)
        assert error.value.kind == "paused"
        with pytest.raises(DemoError):
            api.place(ENTRY)
        assert not exchange.posts


def test_local_limits_and_server_retry_after_never_replay(exchange, monkeypatch):
    from autosali.okx import demo, wire

    # 授时记录和限速判断须共用单调时钟，避免新启动的机器额外触发身份核对。
    clock = Mock(wraps=wire.time, sleep=Mock())
    clock.monotonic.return_value = 100
    monkeypatch.setattr(demo, "time", clock)
    monkeypatch.setattr(wire, "time", clock)
    with exchange.api() as api:
        for _ in range(6):
            api.verify()
        clock.sleep.assert_called_once_with(2)
        once = Mock(return_value=httpx.Response(429, headers={"Retry-After": "9"}))
        exchange.data["trade/fills"] = once
        for seconds in (100, 104, 108):
            clock.monotonic.return_value = seconds
            with pytest.raises(DemoError) as error:
                api.fills(BTC)
            assert error.value.kind == "rate_limit"
        once.assert_called_once()
        exchange.data["trade/fills"] = [FILL]
        clock.monotonic.return_value = 110
        assert [record(r) for r in api.fills(BTC)] == [
            {k: v for k, v in FILL.items() if k != "billId"}
        ]
        assert not exchange.posts


@pytest.mark.parametrize("code", ["51008", "51016"])
def test_rejected_or_duplicate_id_does_not_confer_cancel_authority(exchange, code):
    exchange.post = lambda _: response([dict(ACK, sCode=code)], "1")
    exchange.data["trade/order"] = [dict(ORDER, state="partially_filled")]
    with exchange.api() as api:
        api.start()
        with pytest.raises(DemoError):
            api.place(ENTRY)
        assert api.order(BTC, CLIENT)["ordId"] == "82"
        with pytest.raises(DemoError, match="本模拟会话"):
            api.cancel(BTC, CLIENT)
        assert len(exchange.posts) == 1


def test_no_keychain_no_private_probe(exchange, monkeypatch):
    monkeypatch.setattr(demo_vault, "DemoAPI", partial(DemoAPI, transport=exchange.transport))
    monkeypatch.setattr(demo_vault, "keychain", Mock(side_effect=RuntimeError(KEYS.secret)))
    with pytest.raises(DemoError) as error:
        demo_vault.save(KEYS)
    assert error.value.kind == "keychain" and KEYS.secret not in str(error.value)
    assert not exchange.paths


def test_private_fields_do_not_leave_adapter_and_fixture_is_not_remote(exchange):
    hidden = {
        "uid": KEYS.uid,
        "mainUid": KEYS.uid,
        "posId": "internal-position",
        "apiKey": KEYS.key,
        "secret": KEYS.secret,
        "passphrase": KEYS.passphrase,
        "OK-ACCESS-SIGN": "private-signature",
        "tag": "private-tag",
        "label": "private-label",
        "notes": "private-notes",
        "ip": "private-ip",
        "source": "okx_demo",
        "observedAt": 1,
    }
    exchange.data["account/balance"] = [{**hidden, "details": [{**DETAIL, **hidden}]}]
    exchange.post = lambda _: response([{**ACK, **hidden, "ts": "970"}])
    with exchange.api() as api:
        proof = api.start()
        ack = api.place(ENTRY)
        exchange.data["account/positions"] = [
            dict(
                POSITION, **hidden, realizedPnl="2.30", fundingFee="-0.15", fee="-0.2", uTime="980"
            )
        ]
        exchange.data["trade/order"] = [{**ORDER, **hidden}]
        exchange.data["trade/fills"] = [{**FILL, **hidden, "fillPnl": ""}]
        exchange.data["trade/orders-pending"] = [{**ORDER, **hidden, "state": "partially_filled"}]
        exchange.data["trade/orders-algo-pending"] = [
            {
                **hidden,
                "instType": "SWAP",
                "instId": BTC,
                "algoId": "123",
                "algoClOrdId": CLIENT,
                "state": "live",
                "ordType": "conditional",
                "slTriggerPxType": "mark",
                "slTriggerPx": "96",
            }
        ]
        balance, position = api.balance(), api.positions()[0]
        order, fill = api.order(BTC, CLIENT), api.fills(BTC, "82")[0]
        returned = [balance, position, order, fill, ack, api.open_orders()[0], api.stops()[0]]
        assert proof["source"] == "fixture"
        assert all(record(row) and row["observedAt"] != 1 for row in returned)
        assert ack["ts"] == "970" and order["uTime"] == "1000"
        assert (position["realizedPnl"], position["fundingFee"], position["fee"]) == (
            "2.30",
            "-0.15",
            "-0.2",
        )
        assert fill["fillTime"] == "999" and fill["tradeId"] == "41"
        assert fill["feeCcy"] == "USDT" and fill["fee"] == "-0.001"
        assert "billId" not in fill and "fillPnl" not in fill and "upl" not in balance["details"][0]
        assert "attachAlgoOrds" not in order
        for row in [*returned, balance["details"][0], proof]:
            assert not row.keys() & (hidden.keys() - {"source", "observedAt"})
            assert all(
                secret not in repr(row) for secret in (KEYS.secret, KEYS.key, KEYS.passphrase)
            )
        exchange.data["account/positions"] = [dict(POSITION, fundingFee={"raw": KEYS.secret})]
        with pytest.raises(DemoError) as e:
            api.positions()
        assert KEYS.secret not in str(e.value)


def test_only_reconciled_funding_bills_no_raw_ids_or_assumed_zeros(exchange):
    end = now_ms() - 10_000
    begin = end - 8 * 3_600_000
    bill = {
        "billId": "100",
        "instType": "SWAP",
        "instId": BTC,
        "ccy": "USDT",
        "mgnMode": "isolated",
        "ts": str(end),
        "subType": "173",
        "pnl": "-0.09",
        "balChg": "0",
        "fee": "0",
        "uid": KEYS.uid,
        "notes": KEYS.secret,
    }

    def page(request):
        query = dict(request.url.params)
        subtype = query.pop("subType")
        assert query == {
            "instType": "SWAP",
            "instId": BTC,
            "mgnMode": "isolated",
            "ccy": "USDT",
            "begin": str(begin),
            "end": str(end),
            "limit": "100",
        }
        if subtype == "173":
            return response([bill, bill, dict(bill, billId="102", ts=str(begin + 100), pnl="")])
        assert subtype == "174"
        return response([dict(bill, billId="103", ts=str(begin), subType="174", pnl="0.05")])

    exchange.data["account/bills"] = page
    with exchange.api() as api:
        results = api.funding(BTC, begin, end)
        assert results[0]["ts"] == str(begin) and results[-1]["ts"] == str(end)
        assert [r["fundingFee"] for r in results] == ["0.05", None, "-0.09"]
        assert all(record(r) and r["ccy"] == "USDT" for r in results)
        assert all(
            r.keys().isdisjoint({"billId", "uid", "notes", "pnl", "balChg", "fee"}) for r in results
        )
        assert len({r["fundingId"] for r in results}) == 3
        assert [r["fundingId"] for r in api.funding(BTC, begin, end)] == [
            r["fundingId"] for r in results
        ]
        assert not exchange.posts
        with pytest.raises(DemoError, match="七天"):
            api.funding(BTC, begin - 7 * 86_400_000)


@pytest.mark.parametrize(
    "override",
    [
        {"ccy": "BTC"},
        {"instId": "ETH-USDT-SWAP"},
        {"ts": "1"},
        {"mgnMode": "cross"},
        {"pnl": "0.2"},
        {"subType": "174"},
        {"pnl": "NaN"},
    ],
)
def test_funding_conflict_never_yields_a_cost(exchange, override):
    at = now_ms() - 5_000
    row = {
        "instType": "SWAP",
        "instId": BTC,
        "billId": "10",
        "mgnMode": "isolated",
        "ccy": "USDT",
        "ts": str(at),
        "subType": "173",
        "pnl": "-0.20",
        **override,
    }
    exchange.data["account/bills"] = [row]
    with exchange.api() as api, pytest.raises(DemoError):
        api.funding(BTC, at - 1000, at + 100)
    assert not exchange.posts


@pytest.mark.parametrize(
    "bad",
    [
        {"clOrdId": "other"},
        {"state": "filled"},
        {"state": "mismatch"},
        {"ordId": "83"},
        {"side": "sell"},
        {"px": "111"},
        {"ordId": "0"},
        {"tdMode": "cross"},
        {"sz": "50"},
    ],
)
def test_reject_mismatched_order_evidence(exchange, bad):
    with exchange.api() as api:
        api.start()
        api.place(ENTRY)
        exchange.data["trade/order"] = [{**ORDER, **bad}]
        with pytest.raises(DemoError):
            api.order(BTC, CLIENT)
        assert len(exchange.posts) == 1


def test_order_and_fill_ids_must_agree_in_both_directions(exchange):
    with exchange.api() as api:
        api.order(BTC, CLIENT)
        exchange.data["trade/order"] = [dict(ORDER, clOrdId="different")]
        with pytest.raises(DemoError, match="冲突"):
            api.order(BTC, "different")
        for change in ({"clOrdId": "other"}, {"ordId": "85"}):
            exchange.data["trade/fills"] = [{**FILL, **change}]
            with pytest.raises(DemoError, match="归属"):
                api.fills(BTC)
        assert not exchange.posts


def test_expired_clock_requires_new_identity_before_query(exchange):
    with exchange.api() as api:
        api.verify()
        api._reader._synced_at -= 61
        exchange.data["account/config"] = [dict(CONFIG, uid="345")]
        with pytest.raises(DemoError) as err:
            api.positions()
        assert err.value.kind == "account" and exchange.paths[-2:] == [
            "public/time",
            "account/config",
        ]
        assert "account/positions" not in exchange.paths
    assert api._reader.keys is None


def test_keychain_read_back_and_environment_guards(exchange, keychain, monkeypatch):
    items, store = keychain
    store.set_password.side_effect = lambda *_: None
    with pytest.raises(DemoError, match="写入"):
        demo_vault.save(KEYS)
    items[demo_vault.SERVICE, demo_vault.SLOT] = '["incomplete"]'
    with pytest.raises(DemoError, match="损坏"):
        demo_vault.load()
    store.delete_password.side_effect = lambda *_: None
    with pytest.raises(DemoError, match="删除"):
        demo_vault.delete()
    monkeypatch.setenv("AUTOSALI_ENV", "live")
    with pytest.raises(DemoError) as err:
        demo_vault.configured()
    assert err.value.kind == "environment" and not exchange.posts


def test_network_before_submission_is_distinct_from_unknown_write(exchange):
    exchange.data["public/time"] = Mock(side_effect=httpx.ConnectError(KEYS.secret))
    with exchange.api() as api:
        with pytest.raises(DemoError) as err:
            api.start()
        assert err.value.kind == "network" and not err.value.unknown
        assert KEYS.secret not in repr(err.value) and not exchange.posts
        exchange.data["public/time"] = lambda _: response([], "50004", 400)
        with pytest.raises(DemoError) as err:
            api.start()
        assert err.value.kind == "timeout" and not err.value.unknown


def test_invalid_or_missing_write_codes_cannot_fake_success(exchange):
    exchange.post = lambda _: response([dict(ACK, sCode=KEYS.secret)])
    exchange.data["trade/order"] = lambda _: response([], "50101", 401)
    with exchange.api() as api:
        api.start()
        with pytest.raises(DemoError) as err:
            api.place(ENTRY)
        assert err.value.unknown and KEYS.secret not in str(err.value)
        assert err.value.evidence.order is None and err.value.evidence.fills is None
        assert exchange.paths[-1] == "trade/order" and len(exchange.posts) == 1
        with pytest.raises(DemoError, match="启动"):
            api.place(ENTRY)


def test_incomplete_intent_and_off_tick_price_do_not_reach_exchange(exchange):
    with exchange.api() as api:
        api.start()
        for body in ({}, dict(ENTRY, px="100.00001"), dict(ENTRY, sz="0.0001")):
            with pytest.raises(DemoError):
                api.place(body)
        assert not exchange.posts


def test_invalid_secret_bearing_input_and_bad_response_codes_are_not_echoed(exchange):
    with pytest.raises(DemoError) as absent:
        DemoAPI(None, transport=exchange.transport)
    assert absent.value.kind == "authentication"
    with exchange.api() as api:
        api.start()
        with pytest.raises(DemoError) as invalid:
            api.place({"unexpected": {KEYS.secret}})
        assert invalid.value.kind == "protocol" and KEYS.secret not in repr(invalid.value)
        exchange.data["account/positions"] = [dict(POSITION, ccy=KEYS.secret)]
        with pytest.raises(DemoError) as bad_currency:
            api.positions()
        assert KEYS.secret not in repr(bad_currency.value)
        exchange.data["account/config"] = lambda _: response([], code=KEYS.secret)
        with pytest.raises(DemoError) as bad_code:
            api.verify()
        assert not bad_code.value.code and KEYS.secret not in repr(bad_code.value)
        assert not exchange.posts


def test_missing_order_id_does_not_claim_other_fills_on_same_symbol(exchange):
    exchange.post = lambda _: response([], "50004", 400)
    exchange.data["trade/order"] = lambda _: response([], "51603", 200)
    exchange.data["trade/fills"] = [
        FILL,
        dict(FILL, clOrdId="unrelated", ordId="89", tradeId="99", billId="299"),
    ]
    with exchange.api() as api:
        api.start()
        with pytest.raises(DemoError) as failure:
            api.place(ENTRY)
        evidence = failure.value.evidence
        assert failure.value.unknown and evidence.order is None
        assert [item["clOrdId"] for item in evidence.fills] == [CLIENT]
        assert len(exchange.posts) == 1


def test_trading_account_bill_breakdown_is_signed_separate_and_bounded(exchange):
    end = now_ms() - 1000
    base = {"ts": str(end - 20), "ccy": "USDT", "notes": KEYS.secret}
    rows = [
        dict(base, billId="70", type="1", subType="11", balChg="220"),
        dict(base, billId="71", type="1", subType="12", balChg="-100"),
        dict(base, billId="72", type="2", subType="3", instType="SWAP", instId=BTC, fee="-0.002"),
        dict(base, billId="73", type="8", subType="174", pnl="0.1"),
    ]
    exchange.data["account/bills"] = [*rows, rows[0]]
    with exchange.api() as api:
        assert api.session_bills(end - 100, end) == {
            "source": "fixture",
            "through": end,
            "transfers": "120",
            "tradingFees": "-0.002",
            "funding": "0.1",
        }
        for extra in (
            {"ts": str(end + 1)},
            {"ccy": "ETH"},
            {"subType": "8888"},
            {"balChg": "-220"},
        ):
            exchange.data["account/bills"] = [rows[0] | extra]
            with pytest.raises(DemoError):
                api.session_bills(end - 100, end)
        with pytest.raises(DemoError):
            api.session_bills(end - 7 * 86_400_000, end)
        assert not exchange.posts


def test_bill_two_clocks_and_exact_window(exchange, monkeypatch):
    at = now_ms()
    seen = []

    def page(req):
        assert req.extensions["timeout"]["read"] == 2
        seen.append(dict(req.url.params))
        return response(
            [
                {
                    "type": "2",
                    "instType": "SWAP",
                    "instId": BTC,
                    "ccy": "USDT",
                    "subType": str(i),
                    "ts": str(at - i + 1),
                    "fee": "-0.01" if i % 2 else "0.002",
                    "billId": str(100 - i),
                }
                for i in range(1, 7)
            ]
        )

    exchange.data["account/bills"] = page
    with exchange.api() as api:
        api.verify()
        monkeypatch.setattr(api._reader, "server_ms", lambda: at)
        result = api.session_bills(at - 6, at + 27)
        assert result["through"] == at and result["tradingFees"] == "-0.024"
        assert seen == [{"ccy": "USDT", "limit": "100", "begin": str(at - 5), "end": str(at)}]
        for start, end, check in [
            (at - 1, at + 1001, "bill_future"),
            (at - 7 * 86_400_000, at, "bill_history"),
            (at, at + 8, "bill_window"),
            (at - 2, at - 3, "bill_window"),
        ]:
            with pytest.raises(DemoError) as error:
                api.session_bills(start, end)
            assert error.value.diagnostic == check and not hasattr(error.value, "demo_trace")
        assert len(seen) == 1 and not exchange.posts


@pytest.mark.parametrize(
    "override,check",
    [
        ({"type": "private-value", "subType": "private-value"}, "bill_kind"),
        ({"type": "1", "subType": "173", "pnl": "0"}, "bill_kind"),
        ({"type": "1", "subType": "11", "balChg": "-1"}, "bill_sign"),
        ({"type": "1", "subType": "12", "balChg": "-1", "to": "18"}, "bill_route"),
        ({"type": "1", "subType": "12", "balChg": ""}, "bill_transfer"),
        ({"type": "8", "subType": "173", "pnl": "0.2"}, "bill_funding"),
        ({"type": "8", "subType": "174", "pnl": ""}, "bill_pnl"),
        ({"ts": "1"}, "bill_before"),
        ({"ts": "9999999999999"}, "bill_after"),
        ({"ts": "2026-12-28"}, "bill_timestamp"),
        ({"fee": "NaN"}, "bill_fee"),
        ({"billId": "private-value"}, "bill_id"),
        ({"ccy": "ETH"}, "bill_currency"),
        ({"instType": "SPOT"}, "bill_product"),
        ({"instId": "private-value"}, "bill_symbol"),
    ],
)
def test_bills_no_raw_details_or_partial_totals(exchange, override, check):
    from autosali import demo_fault

    at = now_ms() - 20
    trade = {
        "billId": "822228771",
        "type": "2",
        "subType": "3",
        "ts": str(at),
        "ccy": "USDT",
        "instType": "SWAP",
        "instId": BTC,
        "fee": "0.01",
        "notes": KEYS.secret,
        "ordId": "private-value",
    }
    exchange.data["account/bills"] = [trade, dict(trade, billId="2") | override]
    with exchange.api() as api, pytest.raises(DemoError) as error:
        api.session_bills(at - 100, at)
    safe = demo_fault.export(demo_fault.details(error.value, "bills", at))
    assert (
        safe["faultCheck"] == check
        and safe["faultHTTP"] == 200
        and safe["faultEndpoint"] == "BILLS"
    )
    assert safe["faultBillType"] in {"1", "2", "8", "unknown"}
    assert "private-value" not in json.dumps(safe) and "822228771" not in json.dumps(safe)
    assert KEYS.secret not in json.dumps(safe) and not exchange.posts


def test_bills_bounded_cursor_conflict_and_official_signs(exchange, monkeypatch):
    at = now_ms() - 10
    row = {"type": "8", "subType": "173", "pnl": "-0.0005", "ts": str(at), "ccy": "USDT"}
    batch = [dict(row, billId=str(i)) for i in range(200, 100, -1)]

    def page(req):
        if "after" not in req.url.params:
            return response(batch)
        assert req.url.params["after"] == "101"
        return response(
            [
                batch[-1],
                {
                    **row,
                    "billId": "100",
                    "type": "1",
                    "subType": "11",
                    "from": "6",
                    "to": "18",
                    "balChg": "100",
                },
            ]
        )

    exchange.data["account/bills"] = page
    with exchange.api() as api:
        monkeypatch.setattr(api._reader, "throttle", lambda _: None)
        totals = api.session_bills(at - 1, at)
        assert totals["funding"] == "-0.0500" and totals["transfers"] == "100"
        for rows, check in [
            (batch, "bill_cursor"),
            (batch + [batch[-1]], "bill_page"),
            ([batch[0], dict(batch[0], pnl="-9")], "bill_conflict"),
            ([None], "bill_data"),
        ]:
            exchange.data["account/bills"] = rows
            with pytest.raises(DemoError) as error:
                api.session_bills(at - 1, at)
            assert error.value.diagnostic == check
        assert not exchange.posts


@pytest.mark.parametrize(
    "code", ["51054", "51290", "51149", "51412", "50046", "51004_1102", "51999", "52999", "50199"]
)
def test_ambiguous_write_is_never_a_read_retry(exchange, code):
    exchange.post = lambda _: response([dict(ACK, sCode=code)], "1")
    with exchange.api() as api:
        api.start()
        with pytest.raises(DemoError) as error:
            api.place(ENTRY)
        assert error.value.unknown and error.value.code == code and api._unknown
        from autosali import demo_fault

        fault = demo_fault.details(error.value, "submit", 1000)
        assert demo_fault.export(fault)["faultCode"] == code
        with pytest.raises(DemoError):
            api.place(ENTRY)
        assert len(exchange.posts) == 1


def test_protection_batches_signed_pages_and_partial_failure(exchange):
    """批量只读不跳过翻页，不能把任何一类超时当成无保护。"""
    from threading import Barrier

    from autosali.okx.account import ALGO_TYPES

    first = Barrier(4, timeout=3)
    last = Barrier(len(ALGO_TYPES) - 4, timeout=3)
    samples = []
    fail = False

    def read(req):
        params = req.url.params
        kind = params["ordType"]
        assert params["limit"] == "100"
        samples.append((kind, params.get("after")))
        if "after" in params:
            assert kind == ALGO_TYPES[0] and params["after"] == "101"
            return response([{"algoId": "100", "instType": "SWAP", "instId": BTC}])
        (first if kind in ALGO_TYPES[:4] else last).wait()
        if fail and kind == ALGO_TYPES[-1]:
            raise httpx.ReadTimeout("fixture")
        return response(
            [{"algoId": str(n), "instType": "SWAP", "instId": BTC} for n in range(200, 100, -1)]
            if kind == ALGO_TYPES[0]
            else []
        )

    exchange.data["trade/orders-algo-pending"] = read
    with exchange.api() as api:
        api.verify()
        assert len(api.stops()) == 101
        assert {k for k, _ in samples} == set(ALGO_TYPES) and len(samples) == len(ALGO_TYPES) + 1
        fail = True
        with pytest.raises(DemoError) as exc:
            api.stops()
        assert exc.value.kind == "timeout" and api._reader.algo_pages is None
        exchange.data["trade/orders-algo-pending"] = []
        api._reader._calls.clear()
        assert api.stops() == []
        assert not exchange.posts
