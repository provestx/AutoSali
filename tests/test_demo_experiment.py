"""试验时钟与内存专户。控制路由和实际签名适配器真实运行，所有事件标为夹具。"""

import json
from contextlib import closing
from functools import partial
from threading import Event

import httpx
import pytest
import test_demo_api
from test_account import BTC, KEYS, swap
from test_demo_api import DemoAPI, response
from test_demo_control import CONFIG, redacted, settled, socket
from test_demo_session import AT, records

from autosali import demo_experiment as xp
from autosali import demo_session as runtime
from autosali.control import demo
from autosali.market import DAY, HOUR
from autosali.okx import demo as adapter
from autosali.okx import wire
from autosali.settings import Rejected

exchange, keychain = test_demo_api.exchange, test_demo_api.keychain


def hours():
    return [
        [str(AT - i * HOUR), "100", "101", "99", "100", "1", "1", "100", "1"]
        for i in range(26, 1, -1)
    ]


@pytest.mark.parametrize(
    "bad",
    [
        "late",
        "early",
        "time",
        "future",
        "live",
        "opt",
        "secret",
        "gap",
        "duplicate",
        "volume",
        "open",
        "other",
        "missing",
    ],
)
def test_inputs_strict(bad):
    start = AT - 90000
    req = {**xp.FIXED, "received_utc_ms": start, "candles": hours()}
    assert xp._inputs(req, start)[0] == AT
    if bad == "late":
        start = AT
    if bad == "early":
        start = AT - HOUR - 1
    if bad == "time":
        req["received_utc_ms"] = AT - HOUR - 1
    if bad == "future":
        req["received_utc_ms"] = start + 1
    if bad == "live":
        req["environment"] = "live"
    if bad == "opt":
        req["user_opt_in"] = 1
    if bad == "secret":
        req["uid"] = "fixture"
    if bad == "gap":
        req["candles"][1][0] = str(AT - HOUR)
    if bad == "duplicate":
        req["candles"][1] = req["candles"][0]
    if bad == "volume":
        req["candles"][3][7] = "10"
    if bad == "open":
        req["candles"][0][-1] = "0"
    if bad == "other":
        req["instId"] = "ETH-USDT-SWAP"
    if bad == "missing":
        req["candles"].pop()
    with pytest.raises(Rejected):
        xp._inputs(req, start)


@pytest.fixture
def clock(exchange, monkeypatch):
    clock = [AT - 80000]

    def now():
        return clock[0]

    for module in (runtime, xp, wire, adapter, demo):
        monkeypatch.setattr(module, "now_ms", now)
    monkeypatch.setattr(adapter._Reader, "throttle", lambda *a: None)
    monkeypatch.setattr(xp, "check_model", lambda home: None)

    def worker(home, request):
        t, _, digest = xp._inputs(request, now())
        return {"generated": now(), "t": t, "p": 0.6, "request": digest, "key": xp.forecast_key(t)}

    monkeypatch.setattr(xp, "_run", worker)

    def send(r):
        path = r.url.path.removeprefix("/api/v5/")
        assert r.url.host == "openapi.okx.com" and r.headers.get_list("x-simulated-trading") == [
            "1"
        ]
        if path.startswith("market/"):
            assert r.method == "GET" and not any(k.startswith("ok-access") for k in r.headers)
            if path == "market/history-candles":
                assert r.url.params["after"] == str(AT - HOUR)
                return response(hours())
            assert path == "market/books"
            return response(
                [
                    {
                        "asks": [["100.01", "10", "0", "1"]],
                        "bids": [["99.99", "10", "0", "1"]],
                        "ts": str(now()),
                    }
                ]
            )
        return exchange.send(r)

    exchange.transport = httpx.MockTransport(send)
    exchange.data.update(
        {
            "public/time": lambda r: response([{"ts": str(now())}]),
            "account/bills": [],
            "public/instruments": [swap(instFamily="BTC-USDT", groupId="4")],
            "account/trade-fee": [
                {"instType": "SWAP", "feeGroup": [{"groupId": "4", "taker": "-0.0005"}]}
            ],
            "public/position-tiers": [
                {
                    "instFamily": "BTC-USDT",
                    "tier": "1",
                    "mmr": "0.004",
                    "maxLever": "100",
                    "minSz": "0",
                    "maxSz": "10000",
                }
            ],
            "public/mark-price": lambda r: response(
                [{"instId": BTC, "instType": "SWAP", "markPx": "100", "ts": str(now())}]
            ),
        }
    )
    monkeypatch.setattr(adapter, "DemoAPI", partial(DemoAPI, transport=exchange.transport))
    return clock


def fill(exchange, clock, body):
    oid = str(100 + len(exchange.posts))
    key = body["clOrdId"]
    size = body["sz"]
    trade = {
        "instId": BTC,
        "instType": "SWAP",
        "posSide": "net",
        "ordId": oid,
        "clOrdId": key,
        "side": body["side"],
        "tradeId": oid,
        "billId": oid,
        "fillTime": str(clock[0]),
        "fillSz": size,
        "fillPx": "100",
        "fee": "-0.001",
        "feeCcy": "USDT",
        "fillPnl": "0",
    }
    exchange.data["trade/fills"] = [trade]
    exchange.data["trade/order"] = [
        {
            **body,
            "instType": "SWAP",
            "ordId": oid,
            "state": "filled",
            "reduceOnly": str(body["reduceOnly"]).lower(),
            "uTime": str(clock[0]),
            "accFillSz": size,
        }
    ]
    exchange.data["account/positions"] = (
        []
        if body["reduceOnly"]
        else [
            {
                "instId": BTC,
                "instType": "SWAP",
                "posSide": "net",
                "mgnMode": "isolated",
                "pos": size,
                "avgPx": "100",
                "markPx": "100",
                "uTime": str(clock[0]),
                "upl": "0",
            }
        ]
    )
    exchange.data["trade/orders-algo-pending"] = (
        []
        if body["reduceOnly"]
        else [
            {
                "instId": BTC,
                "instType": "SWAP",
                "posSide": "net",
                "tdMode": "isolated",
                "algoId": "881",
                "algoClOrdId": key,
                "state": "live",
                "reduceOnly": "true",
                "ordType": "conditional",
                "side": "sell",
                "sz": size,
                **body["attachAlgoOrds"][0],
            }
        ]
    )
    return response([{"ordId": oid, "clOrdId": key, "sCode": "0"}])


@pytest.mark.postgres
def test_one_forecast_then_one_entry_and_conditional_finish(pg_db, clock, exchange):
    conn = pg_db[0]
    exchange.post = lambda req: fill(exchange, clock, json.loads(req.content))
    with closing(runtime.DemoSession(conn, KEYS)) as s:
        assert s.connect()["canExperiment"]
        view = s.experiment(Event())
        assert view["state"] == "running" and view["source"] == "fixture"
        assert view["decisions"][0]["predictionKind"] == "prospective"
        assert not exchange.posts
        for _ in range(2):
            s.tick()
        clock[0] = AT + 700
        assert s.tick()["pending"]
        assert len(exchange.posts) == 1 and not exchange.posts[0][1]["reduceOnly"]
        view = s.tick()
        assert view["hasPosition"] and view["protection"]["verified"]
        assert view["change"] and view["fills"][0]["source"] == "fixture"
        assert s.finish()["state"] == "finishing"
        assert s.tick()["state"] == "finishing" and len(exchange.posts) == 1
        clock[0] = AT + DAY + 300
        assert s.tick()["pending"] and len(exchange.posts) == 2
        assert exchange.posts[1][1]["reduceOnly"] and exchange.posts[1][1]["side"] == "sell"
        assert s.tick()["state"] == "ended"
        assert len([e for e in records(conn) if e["kind"] == "decision"]) == 1
        assert len([e for e in records(conn) if e["kind"] == "fill"]) == 2
        assert all(e["source"] == "fixture" for e in records(conn))
        redacted(records(conn))


@pytest.mark.postgres
async def test_finder_confirmation_and_same_session_export(
    pg_db, tmp_path, monkeypatch, clock, exchange, keychain
):
    async with socket(pg_db, tmp_path, monkeypatch) as request:
        initial = await settled(request)
        assert (await request(**CONFIG, revision=initial["revision"]))["ok"]
        paused = await settled(request)
        cmd = {
            "op": "demoExperiment",
            "model": "ProvMO 0.1",
            "contract": xp.CONTRACT,
            "confirmed": True,
            "revision": paused["revision"],
        }
        assert not paused["canExperiment"] and not (await request(**cmd))["ok"]
        # 只在这个测试放行内存传输，保留夹具来源及正式环境的全部其余判定。
        monkeypatch.setattr(
            demo.DemoController, "_official", staticmethod(lambda v: v["source"] == "fixture")
        )
        for bad in (
            {"contract": "unapproved"},
            {"confirmed": 1},
            {"clock": AT},
            {"environment": "live"},
            {"model": "unknown"},
        ):
            assert not (await request(**(cmd | bad)))["ok"]
        assert (await request(**cmd))["ok"]
        assert not (await request(**cmd))["ok"]
        active = await settled(request)
        assert active["experiment"] and active["state"] == "running"
        assert not exchange.posts
        query = {"op": "demoObserve", "sessionId": active["sessionId"], "export": {}}
        page = (await request(**query))["observation"]["export"]
        data = [json.loads(line) for line in page["lines"]]
        assert all(row["independent"] is False and row["a13Eligible"] is False for row in data)
        pred = next(e for e in data if e["kind"] == "decision")
        assert not any(
            e["kind"] == "session" and e.get("state") in ("recovering", "paused") for e in data
        )
        assert pred["predictionKind"] == "prospective"
        assert pred["experimentSha256"] == xp.CONTRACT
        assert pred["recordSha256"] and pred["receivedAt"] <= pred["generatedAt"] < AT
        assert (await request(op="demoEnd", confirmed=True, revision=active["revision"]))["ok"]
        assert (await settled(request))["state"] == "ended"
        assert not exchange.posts
        again = await request(**query)
        assert again["ok"] and again["observation"]["sessionId"] == active["sessionId"]


@pytest.mark.postgres
def test_preflight_rejects_changed_leverage(pg_db, clock, exchange):
    with closing(runtime.DemoSession(pg_db[0], KEYS)) as s:
        assert s.connect()["canExperiment"]
        s.experiment(Event())
        rates = iter(("2", "20"))
        exchange.data["account/leverage-info"] = lambda r: response(
            [{"instId": BTC, "posSide": "net", "mgnMode": "isolated", "lever": next(rates)}]
        )
        clock[0] = AT + 500
        view = s.tick()
        assert view["state"] == "blocked" and not exchange.posts and not view["pending"]
        assert not s.tick()["pending"] and not exchange.posts


@pytest.mark.postgres
def test_lost_ack_no_repeat_on_finish_or_reconnect(pg_db, clock, exchange):
    def timeout(r):
        raise httpx.ReadTimeout("test")

    exchange.post = timeout
    exchange.data["trade/order"] = lambda _: response([], "51603", 200)
    exchange.data["trade/fills"] = []
    with closing(runtime.DemoSession(pg_db[0], KEYS)) as s:
        assert s.connect()["canExperiment"]
        s.experiment(Event())
        clock[0] = AT + 500
        assert s.tick()["pending"] and len(exchange.posts) == 1
        assert s.finish()["finishing"]
        assert s.tick()["pending"]
    with closing(runtime.DemoSession(pg_db[0], KEYS)) as s:
        view = s.connect()
        assert view["pending"] and view["finishing"] and not view["canExperiment"]
        assert s.tick()["pending"] and len(exchange.posts) == 1


@pytest.mark.postgres
def test_wait_then_stop_and_never_reuse_forecast(pg_db, clock, exchange):
    conn = pg_db[0]
    clock[0] = AT - 2 * HOUR
    with closing(runtime.DemoSession(conn, KEYS)) as s:
        s.connect()
        view = s.experiment(Event())
        assert view["state"] == "running" and view["startedAt"] == clock[0]
        assert view["nextTargetAt"] == AT and not view["decisions"] and not exchange.posts
        clock[0] = AT - 90000
        assert len(s.tick()["decisions"]) == 1
        assert s.finish()["state"] == "ended"
    with closing(runtime.DemoSession(conn, KEYS)) as s:
        s.connect()
        view = s.experiment(Event())
        assert "禁止重复" in view["experimentStatus"] and not view["decisions"]
        clock[0] = AT + 10
        assert not s.tick()["pending"] and not exchange.posts
        assert len([e for e in records(conn) if e["kind"] == "decision"]) == 1


@pytest.mark.postgres
async def test_finder_export_run_through_fill_and_wind_down(
    pg_db, tmp_path, monkeypatch, clock, exchange, keychain
):
    import asyncio

    exchange.post = lambda req: fill(exchange, clock, json.loads(req.content))
    monkeypatch.setattr(demo, "PERIOD", 0.04)
    monkeypatch.setattr(
        demo.DemoController, "_official", staticmethod(lambda v: v["source"] == "fixture")
    )

    async with socket(pg_db, tmp_path, monkeypatch) as request:

        async def wait_for(predicate):
            async with asyncio.timeout(4):
                while True:
                    value = (await request(op="snapshot"))["data"]["demo"]
                    if predicate(value):
                        return value
                    await asyncio.sleep(0.02)

        empty = await settled(request)
        assert (await request(**CONFIG, revision=empty["revision"]))["ok"]
        paused = await settled(request)
        assert (
            await request(
                op="demoExperiment",
                model=runtime.MODEL,
                contract=xp.CONTRACT,
                confirmed=True,
                revision=paused["revision"],
            )
        )["ok"]
        active = await settled(request)
        assert active["state"] == "running" and not exchange.posts
        clock[0] = AT + 700
        held = await wait_for(
            lambda s: s.get("hasPosition") and not s.get("pending") and s.get("verified")
        )
        assert held["series"][-1]["at"] == held["lastAccountAt"]
        assert len(exchange.posts) == 1
        assert (await request(op="demoEnd", confirmed=True, revision=held["revision"]))["ok"]
        await wait_for(lambda s: s.get("finishing") and s.get("state") == "finishing")
        assert len(exchange.posts) == 1
        clock[0] = AT + DAY + 700
        ended = await wait_for(lambda s: s["state"] == "ended")
        assert ended["sessionId"] == active["sessionId"] and len(exchange.posts) == 2
        data = await request(op="demoObserve", sessionId=ended["sessionId"], export={})
        assert data["ok"]
        events = [json.loads(line) for line in data["observation"]["export"]["lines"]]
        assert all(
            not e["independent"] and not e["a13Eligible"] and e["source"] == "fixture"
            for e in events
        )
        assert sum(e["kind"] == "fill" and e["fee"] == "-0.001" for e in events) == 2
        assert any(
            e["kind"] == "session" and e.get("manifestSha256") == xp.MANIFEST for e in events
        )
        assert any(
            e["kind"] == "account"
            and e.get("positions")
            and e.get("changeAmount") is not None
            and e.get("billsThrough")
            and e.get("netTransfers") == "0"
            for e in events
        )
        assert any(
            e["kind"] == "order" and e["reduceOnly"] and e["state"] == "filled" for e in events
        )
        redacted(events)


@pytest.mark.postgres
@pytest.mark.parametrize("wrong", ["none", "trigger", "order", "fill"])
def test_only_verified_exchange_protection_can_settle(pg_db, clock, exchange, wrong):
    exchange.post = lambda req: fill(exchange, clock, json.loads(req.content))
    with closing(runtime.DemoSession(pg_db[0], KEYS)) as s:
        s.connect()
        s.experiment(Event())
        clock[0] = AT + 500
        s.tick()
        assert s.tick()["hasPosition"]
        assert s.finish()["state"] == "finishing"
        clock[0] += 5000
        before = exchange.data["trade/orders-algo-pending"][0]
        stamp = str(clock[0])
        size = before["sz"]
        exchange.data.update(
            {
                "account/positions": [],
                "trade/orders-algo-pending": [],
                "trade/order-algo": [
                    dict(
                        before,
                        state="effective",
                        actualSide="tp" if wrong == "trigger" else "sl",
                        triggerTime=stamp,
                        actualSz=size,
                        ordIdList=["662"],
                    )
                ],
                "trade/order": [
                    dict(
                        exchange.data["trade/order"][0],
                        ordId="662",
                        side="sell",
                        ordType="market",
                        clOrdId="",
                        state="live" if wrong == "order" else "filled",
                        reduceOnly="true",
                        uTime=stamp,
                    )
                ],
                "trade/fills": [
                    dict(
                        exchange.data["trade/fills"][0],
                        ordId="662",
                        side="sell",
                        tradeId="671",
                        clOrdId="",
                        fillTime=stamp,
                        fillSz="500" if wrong == "fill" else size,
                    )
                ],
            }
        )
        view = s.tick()
        assert len(exchange.posts) == 1
        if wrong == "none":
            assert view["state"] == "ended" and view["fills"][0]["tradeId"] == "671"
        else:
            assert view["finishing"] and view["hasPosition"] and not view["verified"]
            assert len(view["fills"]) == 1
