"""组合测试只使用真实适配器的内存传输。固定夹具可复核投影，禁止网络。"""

import asyncio
import json
import os
from contextlib import closing
from decimal import Decimal as D
from functools import partial
from pathlib import Path
from threading import Event

import httpx
import pytest
import test_demo_three as previous
from test_account import DETAIL, swap
from test_demo_api import KEYS, DemoAPI, response
from test_demo_control import CONFIG, redacted, settled, socket
from test_demo_session import records

from autosali import demo_portfolio as portfolio
from autosali import demo_three as three
from autosali import demo_three_strategy as strategy
from autosali.control import demo
from autosali.demo_session import DemoSession
from autosali.okx import demo as adapter
from autosali.okx.account import Funds
from autosali.risk.portfolio import Exposure
from autosali.settings import Rejected

exchange, keychain, clock, market = (
    previous.exchange,
    previous.keychain,
    previous.clock,
    previous.market,
)
BTC, ETH = three.SYMBOLS
SOL = "SOL-USDT-SWAP"


@pytest.fixture
def venues(market, exchange, clock, monkeypatch, tmp_path, request):
    package = os.environ.get("TEST_PROVMO_THREE_ZIP")
    if os.environ.get("TEST_PROVMO_UNIFIED"):
        from test_demo_unified import install_fixture

        install_fixture(monkeypatch, tmp_path)
    elif package:
        (tmp_path / three.FILE).write_bytes(Path(package).read_bytes())
    else:
        monkeypatch.setattr(three, "load", lambda _: {})
        monkeypatch.setattr(
            three, "score", lambda m, t, c, v: (0.42, -0.1) if c[0] == "99.5" else (0.60, 0.7)
        )
    # 同分按合约名排序，保留 BTC / ETH 为前两个，独立复核第二笔超时。
    items = {
        s["instId"]: s
        for s in [
            swap(
                k,
                instFamily=k + "-USDT",
                groupId="4",
                maxLmtSz="5000",
                maxMktSz="2500",
                maxStopSz="2400",
                maxTriggerSz="2300",
                minSz="2",
                lotSz="1",
            )
            for k in (
                "BTC",
                "ETH",
                "SOL",
                "XRP",
                *(
                    ("DOGE" if "pair_retry" in request.node.name else "OKB",)
                    if getattr(request.node, "callspec", None)
                    and request.node.callspec.params.get("five")
                    else ()
                ),
            )
        ]
    }
    exchange.products = list(items.values())
    exchange.positions = {}
    exchange.protection = {}
    exchange.orders = {}
    exchange.executions = {}
    exchange.partial = False
    exchange.unknown = None
    exchange.hide = set()
    old = exchange.transport.handler

    def send(req):
        path = req.url.path
        symbol = req.url.params.get("instId")
        if path.endswith("/history-candles") and symbol == ETH:
            assert req.headers["x-simulated-trading"] == "1"
            return response(previous.minutes(clock[0] // three.BAR * three.BAR, previous="99.5"))
        return old(req)

    def reply(req):
        body = json.loads(req.content)
        symbol = body["instId"]
        key = body["clOrdId"]
        side = body["side"]
        oid = str(100 + len(exchange.posts))
        assert body["tdMode"] == "isolated" and body["posSide"] == "net"
        assert key not in exchange.orders
        if symbol == exchange.unknown and not body["reduceOnly"]:
            exchange.hide.add(symbol)
            raise httpx.ReadTimeout("fixture")
        quantity = body["sz"]
        state = "filled"
        if body["reduceOnly"]:
            pos = exchange.positions.pop(symbol)
            assert D(quantity) == abs(D(pos["pos"])) and (side == "sell") == (D(pos["pos"]) > 0)
            exchange.protection.pop(symbol, None)
        else:
            assert symbol not in exchange.positions
            if exchange.partial:
                quantity = "1"
                state = "canceled"
            exchange.positions[symbol] = {
                "instType": "SWAP",
                "instId": symbol,
                "mgnMode": "isolated",
                "posSide": "net",
                "pos": quantity if side == "buy" else "-" + quantity,
                "avgPx": "100",
                "markPx": "100",
                "upl": "0",
                "uTime": str(clock[0]),
                "margin": "1",
            }
            exchange.protection[symbol] = {
                "instType": "SWAP",
                "instId": symbol,
                "tdMode": "isolated",
                "posSide": "net",
                "algoId": oid,
                "algoClOrdId": key,
                "state": "live",
                "reduceOnly": "true",
                "ordType": "conditional",
                "side": "buy" if side == "sell" else "sell",
                "sz": quantity,
                **body["attachAlgoOrds"][0],
            }
        exchange.orders[key] = {
            **body,
            "instType": "SWAP",
            "ordId": oid,
            "state": state,
            "reduceOnly": str(body["reduceOnly"]).lower(),
            "accFillSz": quantity,
            "uTime": str(clock[0]),
        }
        exchange.executions[oid] = {
            "instType": "SWAP",
            "instId": symbol,
            "posSide": "net",
            "ordId": oid,
            "clOrdId": key,
            "side": side,
            "tradeId": oid,
            "billId": oid,
            "fillTime": str(clock[0]),
            "fillSz": quantity,
            "fillPx": "100",
            "fee": "-0.001",
            "feeCcy": "USDT",
            "fillPnl": "0",
        }
        return response([{"ordId": oid, "clOrdId": key, "sCode": "0"}])

    def data(req):
        path = req.url.path.removeprefix("/api/v5/")
        q = req.url.params
        symbol = q.get("instId")
        if path == "account/positions":
            return response([p for k, p in exchange.positions.items() if symbol in (k, None)])
        if path == "trade/orders-algo-pending":
            return response(
                list(exchange.protection.values()) if q["ordType"] == "conditional,oco" else []
            )
        if path == "trade/order":
            if symbol in exchange.hide:
                return response([], code="51603")
            return response([exchange.orders[q["clOrdId"]]])
        if path == "trade/fills":
            return response([exchange.executions[q["ordId"]]] if "ordId" in q else [])
        if path == "public/position-tiers":
            return response(
                [
                    {
                        "instFamily": q["instFamily"],
                        "tier": "1",
                        "mmr": "0.004",
                        "maxLever": "100",
                        "minSz": "0",
                        "maxSz": "10000",
                    }
                ]
            )
        if path == "public/mark-price":
            return response(
                [{"instId": symbol, "instType": "SWAP", "markPx": "100", "ts": str(clock[0])}]
            )
        if path == "account/leverage-info":
            return response(
                [{"instId": symbol, "mgnMode": "isolated", "posSide": "net", "lever": "2"}]
            )
        return response([items[symbol]])

    for route in (
        "account/positions",
        "trade/orders-algo-pending",
        "trade/order",
        "trade/fills",
        "public/position-tiers",
        "public/mark-price",
        "account/leverage-info",
        "account/instruments",
        "public/instruments",
    ):
        exchange.data[route] = data
    exchange.transport = httpx.MockTransport(send)
    exchange.post = reply
    monkeypatch.setattr(adapter, "DemoAPI", partial(DemoAPI, transport=exchange.transport))
    return exchange


@pytest.mark.postgres
@pytest.mark.parametrize("policy", strategy.REVIEWS)
async def test_finder_portfolio(pg_db, venues, clock, monkeypatch, tmp_path, keychain, policy):
    if policy == strategy.COST_REVIEW:
        # 先按原入口核验私有包。成本情景的合成信号不能替代安装器的已知向量。
        verified = three.load(tmp_path)
        monkeypatch.setattr(three, "load", lambda _: verified)
        monkeypatch.setattr(
            three, "score", lambda m, t, c, v: (0.4, -45.0) if c[0] == "99.5" else (0.6, 45.0)
        )
    monkeypatch.setattr(
        demo.DemoController, "_official", staticmethod(lambda v: v["source"] == "fixture")
    )
    monkeypatch.setattr(demo, "PERIOD", 0.15)
    venues.products = venues.products[:2]
    async with socket(pg_db, tmp_path, monkeypatch) as request:
        assert (await request(**CONFIG, revision=(await settled(request))["revision"]))["ok"]
        cmd = {
            "op": "demoThree",
            "confirmed": True,
            "model": three.MODEL,
            "revision": (await settled(request))["revision"],
        }
        assert not (await request(**cmd, contract=strategy.CONTRACT, reviewSha256="f" * 64))["ok"]
        assert not (await request(**cmd, contract=strategy.CONTRACT, featureSha256="0" * 64))["ok"]
        assert not (await request(**cmd, contract=strategy.V2_CONTRACT))["ok"]
        for invalid in (True, 1, 10.5, "5", 26):
            assert not (await request(**cmd, contract=strategy.CONTRACT, notionalPercent=invalid))[
                "ok"
            ]
        assert not (await request(**cmd, contract=strategy.CONTRACT, notionalPercent=10))["ok"]
        assert not (
            await request(
                **cmd, contract=strategy.CONTRACT, notionalPercent=10, sizingSha256="f" * 64
            )
        )["ok"]
        assert (
            await request(
                **cmd,
                contract=strategy.CONTRACT,
                notionalPercent=10,
                sizingSha256=strategy.SIZING,
                reviewSha256=policy,
            )
        )["ok"]
        async with asyncio.timeout(6):
            while True:
                live = await settled(request)
                if not live["pending"] and len(live["account"]["positions"]) == 2:
                    break
                await asyncio.sleep(0.03)
        assert {(o["instId"], o["side"]) for _, o in venues.posts} == {(BTC, "buy"), (ETH, "sell")}
        assert live["reviewSha256"] == policy
        assert live["notionalPercent"] == 10
        if policy == strategy.COST_REVIEW:
            assert live["account"]["openedLong"] == live["account"]["openedShort"] == 1
            for pos in venues.positions.values():
                pos.update(fee="-0.001", fundingFee="0", realizedPnl="-0.001")
            venues.data["account/bills"] = [
                {
                    "instType": "SWAP",
                    "instId": r["instId"],
                    "type": "2",
                    "subType": "3",
                    "ccy": "USDT",
                    "tradeId": r["tradeId"],
                    "billId": r["billId"],
                    "fee": r["fee"],
                    "ts": str(clock[0] + 1),
                }
                for r in venues.executions.values()
            ]
            monkeypatch.setattr(three, "score", lambda *args: (0.5, 0.0))
        clock[0] += three.STEP
        async with asyncio.timeout(6):
            while True:
                live = await settled(request)
                if (
                    live.get("portfolio")
                    and len(live["portfolio"]["items"]) == 2
                    and all(x["extensions"] == 1 for x in live["portfolio"]["items"])
                ):
                    break
                await asyncio.sleep(0.03)
        if policy == strategy.COST_REVIEW:
            assert all(D(p["currentNet"]) == D("-.001") for p in live["account"]["positions"])
            assert all(D(p["sessionNet"]) == D("-.001") for p in live["account"]["symbolTotals"])
            assert live["account"]["predictedFlat"] == 2
        assert len(venues.posts) == 2
        assert all(
            i["covered"] and i["quantity"] == "10" and i["sizeReason"] == "depth"
            for i in live["portfolio"]["items"]
        )
        assert live["portfolio"]["verified"] and D(live["portfolio"]["gross"]) >= 4
        assert (await request(op="demoEnd", revision=live["revision"], confirmed=True))["ok"]
        assert (await request(op="snapshot"))["data"]["demo"]["state"] == "finishing"
        clock[0] += three.STEP
        ended = await settled(request)
        assert ended["state"] == "ended" and not venues.positions
        assert len(venues.posts) == 4 and all(o["reduceOnly"] for _, o in venues.posts[2:])
        page = await request(op="demoObserve", sessionId=live["sessionId"], export={})
        events = [json.loads(line) for line in page["observation"]["export"]["lines"]]
        redacted(events)
        reviews = [e for e in events if e.get("reviewCode") == "renew"]
        assert len(reviews) == 2
        if policy == strategy.COST_REVIEW:
            assert all(e["weakWindows"] == 1 and D(e["switchCostBps"]) > 0 for e in reviews)
            assert all(
                "actualFeeBps" in e and e["fillNet"] == "-0.001"
                for e in events
                if e["kind"] == "fill"
            )
            assert any(
                D(t["netRealized"]) == D("-.001")
                for e in events
                for t in e.get("symbolTotals", [])
                if t["netRealized"]
            )

        if policy in (strategy.TRIAL_REVIEW, strategy.DYNAMIC_REVIEW):
            trials = [e for e in events if "探索信号" in (e.get("reason") or "")]
            assert len(trials) == 2 and all(D(e["edgeAfterCostBps"]) < 0 for e in trials)
        for e in reviews:
            assert e["reviewSha256"] == policy and e["extensions"] == 1
            assert e["nextReviewAt"] == e["previousExitAt"] + three.STEP
            assert e["reviewId"] in {
                f.get("decisionId") for f in events if f.get("predictionKind") == "three_minute"
            }
        assert any(
            e.get("sizeReason") == "depth"
            and e["plannedQty"] == "10"
            and e["notionalPercent"] == 10
            for e in events
        )
        if os.environ.get("TEST_PROVMO_UNIFIED"):
            assert any(
                e.get("unifiedBuild") == "0.1-unified-r1"
                for e in events
                if e.get("predictionKind") == "three_minute"
            )
        assert len([e for e in events if e["kind"] == "fill"]) == 4
        assert {
            e["side"]
            for e in events
            if e.get("predictionKind") == "three_minute" and e["labelStatus"] == "mature"
        } >= {"short", "long"}
        assert any(len(e.get("portfolioItems", [])) == 2 for e in events)


@pytest.mark.postgres
def test_partial_protection_cap_and_independent_exit(pg_db, venues, clock, tmp_path):
    venues.partial = True
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.three_minute(Event())
        for _ in range(4):
            live = s.tick()
        assert len(venues.posts) == len(venues.positions) == 3
        assert all(abs(D(p["pos"])) == 1 for p in venues.positions.values())
        assert all(item["filled"] == "1" and item["covered"] for item in live["portfolio"]["items"])
        venues.protection.pop(BTC)
        assert s.tick()["pending"]
        assert len(venues.posts) == 4 and venues.posts[-1][1]["instId"] == BTC
        assert venues.posts[-1][1]["reduceOnly"] and venues.posts[-1][1]["sz"] == "1"
        assert len(s.tick()["portfolio"]["items"]) == 2
        assert s.finish()["state"] == "finishing"
        clock[0] += three.STEP
        assert len(s.tick()["portfolio"]["items"]) == 2
        assert s.tick()["state"] == "ended" and not venues.positions
        assert len(venues.posts) == 6


@pytest.mark.postgres
def test_restart_exit_only(pg_db, venues, clock, tmp_path):
    venues.products = venues.products[:2]
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        live = s.three_minute(Event())
        s.tick()
        s.tick()
        assert len(venues.positions) == 2
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        view = s.connect()
        assert view["canThree"] and view["resumeExits"] and view["sessionId"] == live["sessionId"]
        clock[0] += three.STEP
        s.tick()
        assert len(venues.posts) == 2
        assert s.three_minute(Event())["state"] == "finishing"
        assert len(venues.posts) == 4 and s.tick()["state"] == "ended"
        assert all(o["reduceOnly"] for _, o in venues.posts[2:])
        assert len([e for e in records(pg_db[0]) if e["kind"] == "fill"]) == 4


@pytest.mark.postgres
def test_unknown_never_replays_or_blocks_other_exit(pg_db, venues, clock, tmp_path):
    venues.products = venues.products[:2]
    venues.unknown = ETH
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.three_minute(Event())
        assert s.tick()["pending"]
        assert len(venues.posts) == 2 and len(venues.positions) == 1
        assert s.snapshot()["reviewRequired"] and s.snapshot()["fault"]["faultEndpoint"] == "PLACE"
        assert s.tick()["pending"]
        assert s.finish()["state"] == "finishing"
        clock[0] += three.STEP
        for _ in range(4):
            status = s.tick()
        assert len(venues.posts) == 3 and venues.posts[-1][1]["instId"] == BTC
        assert venues.posts[-1][1]["reduceOnly"] and not venues.positions
        assert status["state"] == "finishing" and status["pending"]
        assert status["portfolio"]["items"][0]["report"] == "unknown"


def test_gross_does_not_net_sides():
    funds = Funds(D(100), D(90), 1)
    first = Exposure(D(".2"), D(".3"), D(15), D(3))
    portfolio.budget(funds, first, Exposure(D(".1"), D(".2"), D(10), D(2)))
    for value in (
        Exposure(D(".1"), D(".2"), D("10.01"), D(2)),
        Exposure(D(".51"), D(".2"), D(1), D(2)),
        Exposure(D(".1"), D("1.01"), D(1), D(2)),
        Exposure(D(".1"), D(".2"), D(1), D(23)),
    ):
        with pytest.raises(Rejected):
            portfolio.budget(funds, first, value)


def test_zero_volume_diagnosis():
    t = 1798441200000
    rows = previous.minutes(t)
    rows[7][5] = "0"
    with pytest.raises(Rejected):
        three.window(rows, t)
    assert three.diagnose(rows, t, Rejected()) == "zero_volume"
    rows[0][0] = rows[1][0]
    assert three.diagnose(rows, t, Rejected()) == "discontinuous"


@pytest.mark.postgres
def test_separate_deadlines_and_pause(pg_db, venues, clock, tmp_path, monkeypatch):
    from autosali import demo_scan

    venues.products = venues.products[:2]
    monkeypatch.setattr(demo_scan, "BATCH", 1)
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.three_minute(Event())
        first = venues.posts[0][1]["instId"]
        clock[0] += three.BAR
        s.tick()
        live = s.tick()
        assert len({leg["exitAt"] for leg in live["portfolio"]["items"]}) == 2
        assert s.pause()["resumeExits"]
        clock[0] += 2 * three.BAR
        s.tick()
        assert len(venues.posts) == 2
        assert s.three_minute(Event())["state"] == "finishing"
        assert len(venues.posts) == 3 and venues.posts[-1][1]["instId"] == first
        assert len(s.tick()["portfolio"]["items"]) == 1
        clock[0] += three.BAR
        s.tick()
        assert s.tick()["state"] == "ended" and len(venues.posts) == 4


def test_candle_rate_limit_and_mismatch():
    req = httpx.Request("GET", "https://openapi.okx.com/api/v5/market/history-candles")
    reader = adapter._Reader(None, None)
    for code, flag, kind in (
        ("50011", "1", "rate_limit"),
        ("0", "0", "environment"),
        ("50101", "1", "environment"),
    ):
        response = httpx.Response(
            200, request=req, headers={"x-simulated-trading": flag}, json={"code": code, "data": []}
        )
        with pytest.raises(adapter.DemoError) as exc:
            reader._decode(response)
        assert exc.value.kind == kind
    with pytest.raises(adapter.DemoError) as exc:
        reader.throttle(adapter.Endpoint.CANDLES)
    assert exc.value.kind == "rate_limit"


@pytest.mark.postgres
@pytest.mark.parametrize(
    ("kind", "status", "code"),
    [
        ("rate_limit", 429, "50011"),
        ("timeout", None, None),
        ("network", 503, "50001"),
        ("environment", 401, "50101"),
        ("protocol", 200, None),
    ],
)
def test_fault_readonly(pg_db, venues, clock, tmp_path, kind, status, code):
    from autosali.control.demo_research import record

    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        venues.products = []
        s.three_minute(Event())
        transport = venues.transport
        original = transport.handler

        def fail(req):
            if req.url.path.endswith("/account/positions"):
                if status is None:
                    raise httpx.ReadTimeout("secret-uid-private", request=req)
                return httpx.Response(
                    status, json={"code": code, "msg": "secret-uid-private", "data": []}
                )
            return original(req)

        transport.handler = fail
        v = s.tick()
        retry = kind in ("timeout", "network", "rate_limit")
        assert v["state"] == ("running" if retry else "blocked")
        row = v["fault"]
        assert row["faultKind"] == kind and row["faultStage"] == "account"
        assert (
            row["faultHTTP"] == status
            and row["faultEndpoint"] == "POSITIONS"
            and row["faultCode"] == code
        )
        assert "secret-uid-private" not in json.dumps(v)
        transport.handler = original
        s._binding.api._reader._until.clear()
        assert not s.tick()["verified"]
        clock[0] += 1000
        v = s.tick()
        if kind in ("timeout", "network", "rate_limit"):
            assert v["verified"] and v["state"] == "running" and v["fault"]["faultRecovered"]
        else:
            assert not v["verified"] and v["state"] == "blocked"
        assert s._active.is_set() == s._binding.api._running == retry and not venues.posts
        history = records(pg_db[0])
        assert "secret-uid-private" not in json.dumps(history)
        item = next(
            x for x in history if x.get("faultKind") == kind and x.get("faultStage") == "account"
        )
        out = record(pg_db[0], 1, clock[0], item, clock[0])
        assert out[0]["faultRequestId"] == row["faultRequestId"]


@pytest.mark.postgres
def test_unknown_pending_never_auto_resume(pg_db, venues, tmp_path):
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        venues.unknown = BTC
        assert s.three_minute(Event())["pending"]
        assert s._binding.api._unknown
        original = venues.transport.handler

        def fail(req):
            if req.url.path.endswith("/account/positions"):
                raise httpx.ReadTimeout("secret-uid-private")
            return original(req)

        venues.transport.handler = fail
        v = s.tick()
        assert v["fault"]["faultPending"] and not v["verified"]
        venues.transport.handler = original
        for _ in range(3):
            assert s.tick()["state"] == "blocked"
        assert not s.snapshot()["verified"] and len(venues.posts) == 1


@pytest.fixture
def catalog(tmp_path, monkeypatch, historical_strategy_client):
    # 目录测试始终使用合成模型。启用仓外安装夹具时也不能把空字典交给真实评分器。
    monkeypatch.setattr(three, "load", lambda home: {})
    monkeypatch.setattr(
        three, "score", lambda m, t, c, v: (0.42, -0.1) if c[0] == "99.5" else (0.60, 0.7)
    )
    import test_strategy_library as lib

    store = lib.StrategyLibrary(tmp_path)
    monkeypatch.setattr(lib.source.httpx, "stream", lib.GitHub().stream)
    checked = store.execute({"op": "check"})
    installed = store.execute(lib.action("install", checked, lib.EXPLORE))
    store.execute(lib.action("select", installed, lib.EXPLORE))
    freeze = lib.StrategyLibrary.freeze

    def fixture(self, **args):
        assert args["view"]["source"] == "fixture"
        args["view"]["source"] = "okx_demo"
        return freeze(self, **args)

    monkeypatch.setattr(lib.StrategyLibrary, "freeze", fixture)
    return store, lib.FrozenStrategy(lib.EXPLORE).identity


@pytest.mark.postgres
async def test_finder_catalog(pg_db, venues, clock, monkeypatch, tmp_path, keychain, catalog):
    monkeypatch.setattr(
        demo.DemoController, "_official", staticmethod(lambda v: v["source"] == "fixture")
    )
    monkeypatch.setattr(demo, "PERIOD", 0.15)
    monkeypatch.setattr(three, "score", lambda *args: (0.53, 0.1))
    _store, identity = catalog
    async with socket(pg_db, tmp_path, monkeypatch) as request:
        assert (await request(**CONFIG, revision=(await settled(request))["revision"]))["ok"]
        cmd = {
            "op": "demoThree",
            "confirmed": True,
            "model": three.MODEL,
            "revision": (await settled(request))["revision"],
        }
        assert not (await request(**cmd, contract=strategy.CATALOG))["ok"]
        assert not (await request(**cmd, contract=strategy.CONTRACT, **identity))["ok"]
        assert (await request(**cmd, contract=strategy.CATALOG, **identity))["ok"]
        async with asyncio.timeout(6):
            while True:
                live = await settled(request)
                assert live["state"] == "running", live.get("fault")
                if not live["pending"] and len(live["account"]["positions"]) == 1:
                    break
                await asyncio.sleep(0.03)
        assert live["strategy"]["digest"] == identity["strategySha256"]
        assert len(venues.posts) == 1 and live["portfolio"]["limit"] == 1
        assert (await request(op="demoEnd", revision=live["revision"], confirmed=True))["ok"]
        clock[0] += three.STEP
        assert (await settled(request))["state"] == "ended"
        assert len(venues.posts) == 2 and venues.posts[-1][1]["reduceOnly"]
        page = await request(op="demoObserve", sessionId=live["sessionId"], export={})
        events = [json.loads(line) for line in page["observation"]["export"]["lines"]]
        rows = [r for r in events if r.get("predictionKind") == "three_minute"]
        assert rows and all(
            r["side"] == "long"
            and r["comparisonSide"] == "flat"
            and r["experimentSha256"] == strategy.CATALOG
            and r["strategySha256"] == identity["strategySha256"]
            for r in rows
        )
        assert all(r["strategyLimit"] == 1 for r in events if r["kind"] == "fill")


@pytest.mark.postgres
def test_catalog_restart(pg_db, venues, tmp_path, catalog, monkeypatch):
    import test_strategy_library as lib

    store, identity = catalog
    monkeypatch.setattr(three, "score", lambda *args: (0.5, 0))
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        v = s.three_minute(Event(), identity=identity)
        assert v["state"] == "running" and not venues.posts
        store.execute(lib.action("select", store.execute({"op": "status"}), lib.BASELINE))
        assert s.tick()["strategy"]["digest"] == identity["strategySha256"]
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        restored = s.connect()
        assert restored["sessionId"] == v["sessionId"]
        assert restored["strategy"] == v["strategy"]
        with pytest.raises(Rejected):
            s.three_minute(Event())
        with pytest.raises(Rejected):
            s.three_minute(Event(), identity=lib.FrozenStrategy(lib.BASELINE).identity)
        assert s.three_minute(Event(), identity=identity)["state"] == "running"
        assert not venues.posts


def test_display_shanghai():
    from autosali.control.demo_observe import display_time

    assert display_time(1798732800001) == "2027-01-01 00:00:00.001"
    assert display_time(1798675200123) == "2026-12-31 08:00:00.123"


@pytest.mark.postgres
def test_finish_readonly_recheck(pg_db, venues, clock, tmp_path):
    venues.products = []
    original = venues.transport.handler

    def timeout(req):
        if req.url.path.endswith("/account/positions"):
            raise httpx.ReadTimeout("private", request=req)
        return original(req)

    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        old = s.three_minute(Event())
        venues.transport.handler = timeout
        assert s.tick()["recoveryChecks"] == 0
        venues.transport.handler = original
        first = s.finish()
        assert first["finishStep"] == "second" and not first["verified"]
        venues.transport.handler = timeout
        assert s.tick()["finishStep"] == "recheck"
        venues.transport.handler = original
        clock[0] += 1000
        assert s.tick()["finishStep"] == "second"
        assert not s._active.is_set() and not s._binding.api._running
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        clock[0] += 1000
        reopened = s.connect()
        assert reopened["sessionId"] == old["sessionId"] and reopened["finishStep"] == "second"
        assert reopened["baseline"] == old["baseline"]
        assert not reopened["canStart"] and not reopened["verified"]
        assert not s._active.is_set() and not s._binding.api._running
        assert s.tick()["state"] == "ended" and not venues.posts


@pytest.mark.postgres
def test_finish_restart_book(pg_db, venues, clock, tmp_path):
    venues.products = venues.products[:2]
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        old = s.three_minute(Event())
        s.tick()
        s.tick()
        assert s.finish()["finishStep"] == "position"
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        clock[0] += three.STEP
        view = s.connect()
        assert view["finishing"] and view["resumeExits"] and view["sessionId"] == old["sessionId"]
        assert len(venues.posts) == 2 and not s._binding.api._running
        assert s.three_minute(Event())["state"] == "finishing"
        assert len(venues.posts) == 4 and all(row["reduceOnly"] for _, row in venues.posts[2:])
        assert s.tick()["state"] == "ended"


@pytest.mark.postgres
def test_bounded_label_wait(pg_db, venues, clock, tmp_path, monkeypatch):
    from time import monotonic

    from autosali.control.demo_research import record

    gate, called = Event(), Event()

    class Slow:
        def research_minutes(self, *_):
            called.set()
            gate.wait(5)
            raise Rejected("网络延迟")

    monkeypatch.setattr(three, "load", lambda _: {})
    monkeypatch.setattr(three, "score", lambda *_: (0.5, 0))
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        at = clock[0]
        s.three_minute(Event())
        historical = next(e for e in records(pg_db[0]) if e.get("predictionKind") == "three_minute")
        clock[0] += three.STEP
        monkeypatch.setattr(s._binding.api, "public_minutes", Slow)
        start = monotonic()
        try:
            assert s.finish()["state"] == "ended"
            assert called.is_set() and monotonic() - start < 3 and not venues.posts
        finally:
            gate.set()
        assert record(pg_db[0], 1, at, historical, clock[0])[0]["labelStatus"] == "missing"


@pytest.fixture
def multi_catalog(catalog, monkeypatch, request):
    import test_strategy_library as lib
    from test_strategy_portfolio_v2 import signed_channel

    from autosali.strategies.portfolio import PRESETS

    if getattr(request.node, "callspec", None) and request.node.callspec.params.get("five"):
        from test_strategy_portfolio_v3 import five_channel as signed_channel

        from autosali.strategies import contract, library, portfolio
        from autosali.strategies.portfolio import PREVIOUS as PRESETS

        # 从原目录升级，再用 0.6 客户端重新确认两代五币策略。
        for module in (contract, library, portfolio):
            monkeypatch.setattr(module, "APP", "0.6.0")
    if (
        getattr(request.node, "callspec", None)
        and request.node.callspec.params.get("five") == "exits"
    ):
        from test_strategy_portfolio_v4 import exit_channel as signed_channel

        from autosali.strategies.portfolio import CURRENT as PRESETS
    store, _ = catalog
    git = lib.GitHub()
    signed_channel(git)
    monkeypatch.setattr(lib.source.httpx, "stream", git.stream)
    for rule in PRESETS:
        store.execute(lib.action("install", store.execute({"op": "check"}), rule))

    def pick(index, limit):
        selected = PRESETS[index]
        store.execute(lib.action("select", store.execute({"op": "status"}), selected))
        return lib.FrozenStrategy(selected, limit).identity

    return pick


@pytest.mark.postgres
@pytest.mark.parametrize(
    "five,preset,limit",
    [(False, i, n) for i in range(3) for n in range(1, 4)]
    + [(True, 3, n) for n in range(1, 6)]
    + [(True, i, 5) for i in range(3)]
    + [("exits", 3, 5)],
)
async def test_finder_multi_plan(
    pg_db, venues, clock, monkeypatch, tmp_path, keychain, multi_catalog, five, preset, limit
):
    monkeypatch.setattr(
        demo.DemoController, "_official", staticmethod(lambda v: v["source"] == "fixture")
    )
    monkeypatch.setattr(demo, "PERIOD", 0.1)
    # 两侧到 0.5 的距离须相同，否则按 16 位概率排序会优先选择多个多头。
    contract = strategy.EXITS if five == "exits" else strategy.FIVE if five else strategy.MULTI
    maximum = 5 if five else 3
    strength = [(0.5625, 11), (0.54, 6), (0.53, 0.1), (0.505, 0.1)][preset]

    def scores(_model, _t, c, _v):
        p, r = strength
        return (round(1 - p, 4), -r) if c[0] == "99.5" else (p, r)

    monkeypatch.setattr(three, "score", scores)
    identity = multi_catalog(preset, limit)
    combined = limit == 5 and preset == 3
    if combined:
        from autosali.okx import features

        monkeypatch.setattr(features, "INTERVAL", 0)
        old = venues.transport.handler

        def public(req):
            if req.headers.get("x-simulated-trading") == "1":
                return old(req)
            assert req.method == "GET" and not any(k.startswith("ok-access") for k in req.headers)
            if req.url.path.endswith("/public/instruments"):
                return response(venues.products)
            assert req.url.path.endswith("/market/history-candles")
            return response(
                previous.minutes(
                    int(req.url.params["after"]),
                    previous="99.5" if req.url.params["instId"] == ETH else "102",
                )
            )

        venues.transport.handler = public
    async with socket(pg_db, tmp_path, monkeypatch) as request:
        assert (await request(**CONFIG, revision=(await settled(request))["revision"]))["ok"]
        cmd = {
            "op": "demoThree",
            "confirmed": True,
            "model": three.MODEL,
            "revision": (await settled(request))["revision"],
            "contract": contract,
            **(
                {"notionalPercent": 25 if combined else 15, "sizingSha256": strategy.SIZING}
                if limit == 5
                else {}
            ),
            **(
                {"reviewSha256": strategy.REVIEW, "featureSha256": three.PUBLIC} if combined else {}
            ),
            **identity,
        }
        cash = limit == 5 and preset == 2
        if cash:
            cmd.pop("notionalPercent")
            cmd.update(fullBudget=True, sizingSha256=strategy.CASH)
            for error in (
                {"fullBudget": 1},
                {"fullBudget": False},
                {"sizingSha256": strategy.SIZING},
                {
                    "sizingSha256": "ad3ad2a8d1e3d5aa0b6977a9424889e1fc4671add51b545bf0c7f4c7c794bd69"
                },
                {"notionalPercent": 25},
            ):
                assert not (await request(**{**cmd, **error}))["ok"]
            forged = dict(cmd, notionalPercent=-1)
            forged.pop("fullBudget")
            assert not (await request(**forged))["ok"]
        for bad in [True, 0, maximum + 1, 1.5, "2", None]:
            assert not (await request(**{**cmd, "strategyLimit": bad}))["ok"]
        assert not (await request(**{**cmd, "contract": strategy.CATALOG}))["ok"]
        assert not venues.posts
        assert (await request(**cmd))["ok"]
        assert not (await request(**cmd))["ok"]
        async with asyncio.timeout(8):
            while True:
                live = await settled(request)
                assert live["state"] == "running", live.get("fault")
                if not live["pending"] and len(live["account"]["positions"]) == limit:
                    break
                await asyncio.sleep(0.03)
        assert (
            live["strategy"]["rule"]["version"]
            == identity["strategyVersion"]
            == ("0.4.0" if five == "exits" else "0.3.0" if five else "2.0.0")
        )
        assert live["strategy"]["rule"]["id"] == identity["strategyId"]
        assert live["strategy"]["rule"]["maxPositions"] == maximum
        assert live["strategy"]["limit"] == live["portfolio"]["limit"] == limit
        assert live["strategy"]["digest"] == identity["strategySha256"]
        assert len(venues.posts) == len({o["instId"] for _, o in venues.posts}) == limit
        if limit > 1:
            assert {o["side"] for _, o in venues.posts} == {"sell", "buy"}
        assert all(i["covered"] for i in live["portfolio"]["items"])
        if limit == 5:
            assert len(live["threePoints"]) == 5
            if cash:
                assert live["fullBudget"] and live["sizingSha256"] == strategy.CASH
                assert D(live["portfolio"]["usedMargin"]) == 5
            assert live["notionalPercent"] == (0 if cash else 25 if combined else 15) and all(
                o["sz"] == "10" for _, o in venues.posts
            )
        assert D(live["portfolio"]["gross"]) <= D(live["portfolio"]["grossLimit"])
        if limit == maximum:
            view = (await request(op="demoObserve", timeline=True, sessionId=live["sessionId"]))[
                "observation"
            ]
            assert view["positionLimit"] == view["occupiedSlots"] == maximum
            assert f"已核实 {maximum} 币" in str(view["events"])
            assert "买入开多" in str(view["events"]) and "卖出开空" in str(view["events"])
            assert (
                len(
                    {
                        e["scanAt"]
                        for e in records(pg_db[0])
                        if e.get("predictionKind") == "three_minute"
                    }
                )
                == 1
            )
        if combined:
            assert live["reviewSha256"] == strategy.REVIEW and live["featureSha256"] == three.PUBLIC
            assert any(
                item.get("requestedLimit") == item.get("strategyLimit") == 5
                for item in records(pg_db[0])
            )
        multi_catalog((preset + 1) % 3, 1)
        assert (await settled(request))["strategy"] == live["strategy"]
        assert (await request(op="demoEnd", revision=live["revision"], confirmed=True))["ok"]
        clock[0] += three.STEP
        assert (await settled(request))["state"] == "ended" and not venues.positions
        assert len(venues.posts) == limit * 2 and all(
            o["reduceOnly"] for _, o in venues.posts[limit:]
        )
        page = await request(op="demoObserve", sessionId=live["sessionId"], export={})
        events = [json.loads(line) for line in page["observation"]["export"]["lines"]]
        redacted(events)
        predictions = [e for e in events if e.get("predictionKind") == "three_minute"]
        assert predictions and all(
            e["experimentSha256"] == contract and e["labelStatus"] == "mature" for e in predictions
        )
        if cash:
            assert all(e["fullBudget"] and e["sizingSha256"] == strategy.CASH for e in predictions)
            assert any("cashRemaining" in e for e in events if e["kind"] == "account")
            assert any(
                l["leverage"] == 2 and D(l["plannedMargin"]) * 2 == D(l["plannedNotional"])
                for e in events
                if e.get("fullBudget")
                for l in e.get("portfolioItems", [])
            )
        if preset > 0:
            assert all(e["comparisonSide"] == "flat" for e in predictions)
        assert len([e for e in events if e["kind"] == "fill"]) == limit * 2
        if limit == maximum:
            assert {e["tradeAction"] for e in events if e["kind"] == "fill"} == {
                "open_long",
                "open_short",
                "close_long",
                "close_short",
            }
            assert all(
                e["submittedAt"]
                for e in events
                if e["kind"] == "order" and e["state"] == "accepted"
            )
            timeline = (
                await request(op="demoObserve", timeline=True, sessionId=live["sessionId"])
            )["observation"]
            assert timeline["occupiedSlots"] == 0 and timeline["positionLimit"] == maximum
            assert "卖出平多" in str(timeline["events"]) and "买入平空" in str(timeline["events"])
        assert any(
            e.get("ruleVersion") == strategy.NAMES[contract] and e["kind"] == "session"
            for e in events
        )
        for row in events:
            if row["kind"] in ("order", "fill") or "strategySha256" in row:
                assert strategy.from_fields(row).identity == identity


@pytest.mark.postgres
@pytest.mark.parametrize("five", [False, True])
def test_v2_resume_no_plan_replacement(
    pg_db, venues, tmp_path, multi_catalog, monkeypatch, clock, five
):
    limit = 5 if five else 2
    identity = multi_catalog(2, limit)
    monkeypatch.setattr(three, "score", lambda *args: (0.53, 0.1))
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as session:
        session.connect()
        view = session.three_minute(Event(), identity=identity)
        for _ in range(limit):
            result = session.tick()
        assert len(venues.positions) == limit
        assert {row["origin"] for row in result["account"]["positions"]} == {"session"}
        assert session.finish()["finishing"]
    multi_catalog(0, 3)
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as session:
        restored = session.connect()
        assert restored["strategy"] == view["strategy"] and restored["resumeExits"]
        clock[0] += three.STEP
        assert len(venues.posts) == limit
        assert {row["origin"] for row in restored["account"]["positions"]} == {"restored"}
        assert session.three_minute(Event())["finishing"]
        assert session.tick()["state"] == "ended"
        assert len(venues.posts) == limit * 2 and all(
            o["reduceOnly"] for _, o in venues.posts[limit:]
        )


@pytest.mark.postgres
@pytest.mark.parametrize("five", [False, True])
def test_v2_partial_and_unknown_block_new_risk(
    pg_db, venues, tmp_path, multi_catalog, monkeypatch, clock, five
):
    identity = multi_catalog(2, 5 if five else 3)
    monkeypatch.setattr(
        three, "score", lambda m, t, c, v: (0.47, -0.1) if c[0] == "99.5" else (0.53, 0.1)
    )
    venues.partial = True
    venues.unknown = ETH
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as session:
        session.connect()
        session.three_minute(Event(), identity=identity)
        for _ in range(4):
            status = session.tick()
        assert status["reviewRequired"] and status["pending"]
        assert len(venues.posts) == 2 and len(venues.positions) == 1
        assert venues.positions[BTC]["pos"] == "1"
        assert session.finish()["finishing"]
        clock[0] += three.STEP
        for _ in range(3):
            status = session.tick()
        assert status["finishing"] and status["pending"] and not venues.positions
        assert len(venues.posts) == 3 and venues.posts[-1][1]["reduceOnly"]


@pytest.mark.postgres
def test_v2_empty_resume_identity_and_closing(
    pg_db, venues, tmp_path, multi_catalog, monkeypatch, clock
):
    identity = multi_catalog(1, 2)
    monkeypatch.setattr(three, "score", lambda *args: (0.53, 0.1))
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as session:
        session.connect()
        original = session.three_minute(Event(), identity=identity, target_percent=20)
        assert original["state"] == "running" and not venues.posts
        session.pause()
    multi_catalog(2, 3)
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as session:
        assert session.connect()["strategy"] == original["strategy"]
        with pytest.raises(Rejected):
            session.three_minute(
                Event(), identity={**identity, "strategyLimit": 3}, target_percent=20
            )
        with pytest.raises(Rejected):
            session.three_minute(Event(), identity=identity, target_percent=25)
        assert (
            session.three_minute(Event(), identity=identity, target_percent=20)["state"]
            == "running"
        )
        original_handler = venues.transport.handler

        def fail(req):
            if req.url.path.endswith("/account/positions"):
                raise httpx.ReadTimeout("fixture", request=req)
            return original_handler(req)

        venues.transport.handler = fail
        assert session.finish()["finishing"]
        venues.transport.handler = original_handler
    clock[0] += 1000
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as session:
        resumed = session.connect()
        assert resumed["finishStep"] == "second" and resumed["strategy"] == original["strategy"]
        assert session.tick()["state"] == "ended" and not venues.posts


@pytest.mark.postgres
def test_bills_warning_backoff_recovery_and_multi_exit(pg_db, venues, clock, tmp_path):
    from autosali.control.demo_research import record

    venues.products = venues.products[:2]
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.three_minute(Event())
        clock[0] += 250
        bad = {
            "billId": "12345678901",
            "ccy": "USDT",
            "ts": str(clock[0]),
            "instType": "SWAP",
            "instId": BTC,
            "fee": "",
            "type": "2",
            "subType": "3",
            "notes": "private-value",
        }
        venues.data["account/bills"] = [bad]
        for _ in range(4):
            live = s.tick()
        assert live["state"] == "running" and live["verified"] and live["bills"] is None
        assert live["fault"]["faultCheck"] == "bill_fee"
        assert len(venues.positions) == len(venues.posts) == 2
        assert all(v["covered"] for v in live["portfolio"]["items"])
        clock[0] += 9999
        assert s.tick()["fault"]["faultCount"] == 1
        clock[0] += 1
        again = s.tick()["fault"]
        assert again["faultCount"] == 2 and again["faultFirst"] == live["fault"]["faultFirst"]
        assert again["faultRetryAt"] == clock[0] + 20000 and again["faultLast"] == clock[0]
        venues.data["account/bills"] = [dict(bad, fee="-0.003")]
        clock[0] += 19999
        assert s.tick()["bills"] is None
        clock[0] += 1
        ok = s.tick()
        assert ok["fault"]["faultRecovered"] == clock[0] and "faultRetryAt" not in ok["fault"]
        assert ok["bills"]["tradingFees"] == "-0.003" and ok["state"] == "running"
        history = [x for x in records(pg_db[0]) if x.get("faultStage") == "bills"]
        assert len(history) == 3 and "private-value" not in json.dumps(history)
        exported = record(pg_db[0], 1, clock[0], history[-1], clock[0])[0]
        assert exported["faultBillType"] == "2" and exported["faultBillSubType"] == "3"
        assert exported["faultCheck"] == "bill_fee" and exported["faultRecovered"] == clock[0]
        venues.data["account/bills"] = lambda _: response([], code="50011", status=429)
        clock[0] += 500
        v = s.tick()
        assert v["fault"]["faultKind"] == "rate_limit" and v["bills"] is None
        assert s.finish()["state"] == "finishing"
        clock[0] += three.STEP
        for _ in range(4):
            v = s.tick()
            if v["state"] == "ended":
                break
        assert v["state"] == "ended" and len(venues.posts) == 4
        assert not venues.positions and all(order["reduceOnly"] for _, order in venues.posts[2:])


@pytest.mark.postgres
@pytest.mark.parametrize(
    "code,kind", [("50101", "environment"), ("50120", "permission"), ("50102", "clock")]
)
def test_bills_never_downgrade_safety_failure(pg_db, venues, clock, tmp_path, code, kind):
    venues.products = []
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.three_minute(Event())
        clock[0] += 1500
        venues.data["account/bills"] = lambda _: response([], code=code, msg="private-value")
        v = s.tick()
        assert v["state"] == "blocked" and not v["verified"]
        assert v["fault"]["faultKind"] == kind and v["fault"]["faultStage"] == "bills"
        assert not venues.posts and not s._binding.api._running
        assert "private-value" not in json.dumps(records(pg_db[0]))


def test_five_absolute_budget():
    funds = Funds(D(100), D(90), 1)
    full = Exposure(D(2), D(4), D(20), D(20))
    extra = Exposure(D(".5"), D(1), D(5), D(5))
    portfolio.budget(funds, full, extra, slots=5)
    for value in (
        Exposure(D(".1"), D(".2"), D("5.01"), D(1)),
        Exposure(D(".1"), D(".2"), D(1), D("5.01")),
    ):
        with pytest.raises(Rejected):
            portfolio.budget(funds, Exposure(), value, slots=5)
    with pytest.raises(Rejected):
        portfolio.budget(funds, full + extra, extra, slots=5)


@pytest.mark.postgres
def test_existing_currencies_and_foreign_position_only_observed(pg_db, venues, clock, tmp_path):
    from test_account import DETAIL

    assets = [
        dict(
            DETAIL,
            ccy=k,
            eq="2",
            cashBal="2",
            availBal="2",
            eqUsd="42" if k != "OKB" else "",
            uid="NEVER",
        )
        for k in ("BTC", "ETH", "OKB")
    ]
    venues.data["account/balance"] = [
        {"details": [DETAIL, *assets], "totalEq": "10321.6", "uid": "NEVER"}
    ]
    venues.positions[BTC] = {
        "instId": BTC,
        "instType": "SWAP",
        "pos": "-2",
        "avgPx": "100",
        "markPx": "99",
        "upl": "2",
        "uTime": str(clock[0]),
        "mgnMode": "isolated",
        "posSide": "net",
        "notionalUsd": "-198",
    }
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        view = s.connect()
        snapshot = view["account"]
        assert "NEVER" not in str(view)
        assert snapshot["equity"] == DETAIL["eq"] and snapshot["available"] == DETAIL["availBal"]
        assets = snapshot["assetOverview"]
        assert assets["totalEq"] == "10321.6" and [i["ccy"] for i in assets["currencies"]] == [
            "USDT",
            "BTC",
            "ETH",
            "OKB",
        ]
        assert assets["currencies"][-1]["eqUsd"] is None
        assert (
            snapshot["positions"][0]["origin"] == "unclaimed"
            and snapshot["positions"][0]["notionalUsd"] == "198"
        )
        assert not view["resumeExits"] and not view["canThree"] and not view["canStart"]
        with pytest.raises(Rejected):
            s.three_minute(Event())
        s.tick()
        assert "assetOverview" not in str(records(pg_db[0])) and not venues.posts


@pytest.mark.postgres
def test_restart_unknown_protection_must_not_claim_position(pg_db, venues, clock, tmp_path):
    venues.products = venues.products[:2]
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.three_minute(Event())
        s.tick()
        s.tick()
        assert len(venues.posts) == 2
    venues.protection[BTC]["algoClOrdId"] = "different"
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        restored = s.connect()
        assert restored["reviewRequired"] and not restored["portfolio"]["verified"]
        clock[0] += three.STEP
        assert s.three_minute(Event())["finishing"]
        assert s.tick()["finishing"] and set(venues.positions) == {BTC}
        assert len(venues.posts) == 3 and venues.posts[-1][1]["reduceOnly"]


@pytest.mark.postgres
@pytest.mark.parametrize("five", [True])
@pytest.mark.parametrize(
    "scenario",
    ["normal", "pause", "finish", "restart", "unknown", "uid", "stop", "future", "timeout"],
)
def test_pair_retry(pg_db, venues, clock, tmp_path, multi_catalog, monkeypatch, five, scenario):
    doge = "DOGE-USDT-SWAP"
    venues.products = [i for i in venues.products if i["instId"] in (doge, ETH)]
    identity = multi_catalog(3, 5)
    monkeypatch.setattr(three, "score", lambda *_: (0.48, -0.1))
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.three_minute(Event(), identity=identity, rolling=True)
        s.tick()
        v = s.tick()
        assert len(venues.positions) == len(venues.protection) == 2 and not v["pending"]
        assert all(body["side"] == "sell" for _, body in venues.posts)
        api = s._binding.api
        generation = api._generation
        clock[0] = clock[0] // three.BAR * three.BAR + three.STEP - 15000
        for i in range(3):
            venues.data["account/balance"] = [
                {"details": [dict(DETAIL, uTime=str(clock[0] + 250))]}
            ]
            v = s.tick()
            assert (
                v["fault"]["faultCheck"] == "time_usdt_ahead" and v["fault"]["faultCount"] == i + 1
            )
            assert v["recoveryChecks"] == 0 and api._write_hold and not v["verified"]
            clock[0] += 5000
        venues.data["account/balance"] = [{"details": [DETAIL]}]
        if scenario == "restart":
            s.close()
            with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as other:
                assert other.connect()["resumeExits"]
                other.tick()
                assert not other._active.is_set() and len(venues.posts) == 2
            return
        if scenario == "finish":
            v = s.finish()
        else:
            v = s.tick()
        assert v["recoveryChecks"] == 1 and len(venues.posts) == 2 and api._write_hold
        if scenario == "pause":
            s.pause()
        if scenario == "stop":
            venues.protection.pop(doge)
        if scenario == "unknown":
            api._unknown = True
        if scenario == "uid":
            venues.data["account/config"] = [{}]
        if scenario == "future":
            venues.data["account/balance"] = [
                {"details": [dict(DETAIL, uTime=str(clock[0] + 1001))]}
            ]
        if scenario == "timeout":
            clock[0] += 91000
        v = s.tick()
        if scenario in ("normal", "finish"):
            assert v["verified"] and v["fault"]["faultRecovered"] and not api._write_hold
            assert len(venues.posts) == 4 and not venues.positions
            assert all(b["reduceOnly"] and b["side"] == "buy" for _, b in venues.posts[2:])
            assert api._generation == generation
            after = s.tick()
            assert after["state"] == ("ended" if scenario == "finish" else "running")
            if scenario == "normal":
                s.tick()
            assert len(venues.posts) == 4
        else:
            assert not s._active.is_set() and not api._running
            if scenario == "future":
                assert v["fault"]["faultCheck"] == "time_usdt_future"
            if scenario == "stop":
                assert v["fault"]["faultCheck"] == "recheck_book"
            s.tick()
            assert len(venues.posts) == 2


def test_gap_counts_are_window_minutes(monkeypatch):
    from autosali.control import demo_observe, demo_research

    t = 1798441200000
    rows = previous.minutes(t)
    for index in (0, 7, 30):
        rows[index][5:8] = ["0"] * 3

    class Market:
        def research_minutes(self, *args):
            return rows, t + 100

    row, _ = three.assess(Market(), {}, BTC, t, None, True)
    row.update(scanAt=t, source="fixture", sessionId="fixture", experimentSha256=strategy.CONTRACT)
    assert row["lastZeroAt"] == t - three.BAR and row["zeroMinutes"] == 3
    detail = demo_observe._event(1, t + 100, row)
    assert "3 / 31" in str(detail) and "vol" in str(detail)
    export = demo_research.record(None, 1, t + 100, row, t + 101)[0]
    assert export["zeroMinutes"] == 3 and export["marketEnvironment"] == "fixture"
    rows[3][6] = "unknown"
    assert three.diagnose(rows, t, Rejected()) == "invalid"
    assert three.diagnose(rows[1:], t, Rejected()) == "incomplete"


@pytest.mark.parametrize("scope", ["usdt", "account", "other"])
def test_bounded_clock_retry(venues, clock, scope):
    t = clock[0]
    with venues.api() as api:
        api.verify()
        values = {"details": [DETAIL]}
        if scope == "usdt":
            values["details"] = [dict(DETAIL, uTime=str(t + 50))]
        elif scope == "account":
            values["uTime"] = str(t + 50)
        else:
            values["details"].append(
                dict(DETAIL, ccy="ETH", eq="1", availBal="1", uTime=str(t + 50))
            )
        venues.data["account/balance"] = [values]
        with pytest.raises(adapter.DemoError) as exc:
            api.balance()
        assert exc.value.diagnostic == f"time_{scope}_ahead"
        venues.data["public/time"] = [{"ts": str(t + 60)}]
        assert api.balance()["details"][0]["uTime"] == values["details"][0]["uTime"]
        assert not venues.posts


@pytest.mark.parametrize("side", ["buy", "sell"])
@pytest.mark.parametrize(
    "name,lot,available,cap,other,expected",
    [
        ("budget", "0.5", "4500", "9999", "0", "lot"),
        ("stop", "1", "4500", "37", "0", "exchange"),
        ("available", "0.1", "1510", "9999", "0", "available"),
        ("exposure", "1", "4500", "9999", "490", "exposure"),
        ("low", "1", "1500", "9999", "0", "available"),
    ],
)
def test_sized_terms(venues, clock, side, name, lot, available, cap, other, expected):
    from autosali.demo_experiment_risk import proposal

    original = venues.transport.handler

    def deep(req):
        if req.url.path.endswith("/market/books"):
            return response(
                [
                    {
                        "asks": [["100.01", "500", "0", "1"]],
                        "bids": [["99.99", "500", "0", "1"]],
                        "ts": str(clock[0]),
                    }
                ]
            )
        return original(req)

    venues.transport.handler = deep
    venues.products[0].update(lotSz=lot, maxStopSz=cap)
    balance = Funds(D(5000), D(available), clock[0])
    held = Exposure(notional=D(other))
    with venues.api() as api:
        api.verify()
        sizing = {}

        def request():
            return proposal(
                api._reader,
                balance,
                side,
                clock[0],
                reference=D(100),
                other=held,
                target_percent=10,
                slots=3,
                sizing=sizing,
            )

        if name == "low":
            with pytest.raises(Rejected):
                request()
            assert sizing["plannedQty"] == "0"
        else:
            order, _ = request()
            assert order.quantity > D(2) and order.quantity % D(lot) == 0
            assert held.notional + order.reservation.notional <= D(500)
            assert order.reservation.notional * 3 <= D(500)
            assert order.quantity <= D(cap)
            portfolio.budget(balance, held, order.reservation, slots=3)
        assert sizing["sizeReason"] == expected
        assert not venues.posts


@pytest.mark.postgres
def test_preflight_clock_skips_unsent_intent(pg_db, venues, clock, tmp_path, monkeypatch):
    original = DemoAPI._check_entry

    def check(api, *args, **kwargs):
        venues.data["account/balance"] = [{"details": [dict(DETAIL, uTime=str(clock[0] + 300))]}]
        try:
            return original(api, *args, **kwargs)
        finally:
            venues.data["account/balance"] = [{"details": [DETAIL]}]

    monkeypatch.setattr(DemoAPI, "_check_entry", check)
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        first = s.three_minute(Event())
        assert first["recoveryChecks"] == 0 and not first["pending"]
        assert s.tick()["recoveryChecks"] == 1
        assert s.tick()["verified"] and s.tick()["state"] == "running"
        assert not venues.posts and not s._state["book"]
        assert any(
            r.get("state") == "rejected" and "未发送" in r["reason"] for r in records(pg_db[0])
        )


@pytest.mark.postgres
@pytest.mark.parametrize("five", [True])
@pytest.mark.parametrize(
    "scenario", ["renew", "reverse", "stale", "input", "cost", "stop", "restart", "limit", "flat"]
)
def test_rolling_portfolio(
    pg_db, venues, clock, tmp_path, multi_catalog, monkeypatch, five, scenario
):
    identity = multi_catalog(3, 5)
    count = 5 if scenario == "renew" else 1
    venues.products = venues.products[:count]
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        v = s.three_minute(Event(), identity=identity, target_percent=10, rolling=True)
        for index in range(count):
            assert v["portfolio"]["checkingReceipt"] and len(venues.posts) == index + 1
            v = s.tick()
        assert v["reviewSha256"] == strategy.REVIEW
        assert len(venues.posts) == len(venues.positions) == count and not v["pending"]
        original = dict(venues.protection)
        for i in range(9 if scenario == "limit" else 3 if scenario == "renew" else 1):
            clock[0] += three.STEP
            v = s.tick()
            assert len(venues.posts) == count, (
                v["state"],
                v.get("experimentStatus"),
                [x for x in records(pg_db[0]) if x.get("reviewCode")],
            )
            assert venues.protection == original
            assert all(r["extensions"] == i + 1 and r["covered"] for r in v["portfolio"]["items"])
        if scenario == "restart":
            s.close()
            with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as other:
                restored = other.connect()
                assert restored["resumeExits"] and restored["reviewSha256"] == strategy.REVIEW
                clock[0] += three.STEP
                other.tick()
                assert len(venues.posts) == 1
                assert other.three_minute(Event())["finishing"]
                assert other.tick()["state"] == "ended"
                assert len(venues.posts) == 2
            return
        if scenario == "renew":
            s.finish()
        if scenario == "reverse":
            monkeypatch.setattr(three, "score", lambda *_: (0.42, -0.1))
        if scenario == "flat":
            monkeypatch.setattr(three, "score", lambda *_: (0.5, 0.0))
        if scenario == "input":
            monkeypatch.setattr(three, "load", lambda *_: None)
        if scenario == "cost":
            original_market = s._binding.api.review_market
            monkeypatch.setattr(
                s._binding.api,
                "review_market",
                lambda *args: (*original_market(*args)[:4], D(6), D(0)),
            )
        if scenario == "stop":
            venues.protection.clear()
        clock[0] += three.STEP + (31000 if scenario == "stale" else 0)
        s.tick()
        v = s.tick()
        assert len(venues.posts) == 2 * count and all(
            o["reduceOnly"] for _, o in venues.posts[count:]
        )
        assert not venues.positions
        if scenario == "renew":
            assert v["state"] == "ended"
        rows = records(pg_db[0])
        assert all(
            r["targetEnd"] - r["targetStart"] == three.STEP
            for r in rows
            if r.get("predictionKind") == "three_minute"
        )
        assert sum(r.get("reviewCode") == "renew" for r in rows) == (i + 1) * count
        if scenario not in ("renew", "stop"):
            assert any(r.get("reviewCode") == scenario for r in rows)


@pytest.mark.postgres
@pytest.mark.parametrize(
    "case",
    ["valid", "missing", "clock", "zero", "mismatch", "redirect", "price", "retry", "refusal"],
)
def test_public_feature_isolation(pg_db, venues, clock, tmp_path, monkeypatch, case):
    from autosali.control.demo_research import record
    from autosali.okx import features

    monkeypatch.setattr(features, "INTERVAL", 0)
    monkeypatch.setattr(features.wire, "now_ms", lambda: clock[0])
    venues.products = venues.products[:1]
    old = venues.transport.handler
    calls = []

    def get(req):
        if "x-simulated-trading" in req.headers:
            assert req.headers["x-simulated-trading"] == "1" and not req.url.path.endswith(
                "history-candles"
            )
            return old(req)
        assert req.method == "GET" and req.url.host == "openapi.okx.com"
        assert not any(
            h.startswith("ok-access") or h in {"authorization", "cookie"} for h in req.headers
        )
        if req.url.path == "/api/v5/public/instruments":
            live = dict(venues.products[0], tickSz="0.1")
            if case == "mismatch":
                live["ctVal"] = "123"
            return response([live])
        assert req.url.path == "/api/v5/market/history-candles"
        assert req.url.params["instId"] == BTC
        calls.append(req.url.params["after"])
        if case == "refusal":
            return response(status=403)
        if case == "redirect":
            return httpx.Response(302, headers={"location": "https://invalid.invalid/"})
        rows = previous.minutes(int(calls[-1]), last="105" if case == "price" else "100")
        if case == "zero":
            rows[12][5] = "0"
        if case == "clock":
            clock[0] += 45000
        if case == "missing" or (case == "retry" and len(calls) == 1):
            rows[0][8] = "0"
        return response(rows)

    venues.transport.handler = get
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as session:
        session.connect()
        view = session.three_minute(Event(), target_percent=10, rolling=True, public_input=True)
        assert view["featureSha256"] == three.PUBLIC
        if case in ("mismatch", "zero", "missing", "clock"):
            assert not view.get("fault") and not [
                r for r in records(pg_db[0]) if r["kind"] == "error"
            ]
        if case == "mismatch":
            assert not calls and view["threeScan"]["scanEligible"] == 0
            assert view["threeScan"]["scanPublicExcluded"] == 1
            assert view["publicFilters"] == {BTC: "public_face"}
        if case in ("redirect", "refusal"):
            assert view["fault"]["instId"] == BTC and view["fault"]["faultEndpoint"] == "CANDLES"
        if case not in ("valid", "retry"):
            assert not venues.posts
            assert view["threeScan"]["scanPredicted"] == int(case == "price"), view.get("fault")
            return
        assert len(calls) == 1 + (case == "retry")
        assert len(venues.posts) == 1, view
        session.tick()
        clock[0] += three.STEP
        v = session.tick()
        assert v["portfolio"]["items"][0]["extensions"] == 1
        assert len(venues.posts) == 1
        events = records(pg_db[0])
        labels = [x for x in events if x.get("predictionKind") == "three_minute_label"]
        assert len(labels) == 1 and labels[0]["featureSha256"] == three.PUBLIC
        forecast = next(x for x in events if x.get("predictionKind") == "three_minute")
        assert forecast["forecastKeySha256"] == labels[0]["forecastKeySha256"]
        public = dict(forecast, source="local", dataSource=three.PUBLIC_SOURCE)
        report = record(None, 1, forecast["generatedAt"], public, forecast["generatedAt"])[0]
        assert report["marketEnvironment"] == "okx_public" and report["featureTick"] == "0.1"
        with pytest.raises(Rejected):
            record(
                None,
                1,
                forecast["generatedAt"],
                dict(public, dataSource="okx_public_history_candles_1m"),
                forecast["generatedAt"],
            )
        assert next(x for x in events if x.get("sizeCaps"))["sizeCaps"]["depth"] == "10"
        session.finish()
        clock[0] += three.STEP
        session.tick()
        assert session.tick()["state"] == "ended"
        assert len(venues.posts) == 2 and venues.posts[1][1]["reduceOnly"]


@pytest.mark.postgres
@pytest.mark.parametrize("five", [True])
@pytest.mark.parametrize(
    "case",
    ["both", "parallel", "unsafe", "pause", "restart", "clock", "identity", "missing", "stamp"],
)
def test_receipt_scope(pg_db, venues, clock, tmp_path, multi_catalog, monkeypatch, five, case):
    identity = multi_catalog(3, 5)
    venues.products = venues.products[: 2 if case in ("parallel", "unsafe") else 1]
    original = venues.data["trade/fills"]
    delayed = {BTC, ETH}

    def fills(request):
        q = request.url.params
        if q["instId"] in delayed:
            if case == "identity":
                return response([dict(venues.executions[q["ordId"]], side="sell")])
            if case == "clock":
                return response([dict(venues.executions[q["ordId"]], fillTime=str(clock[0] + 50))])
            return response([])
        return original(request)

    venues.data["trade/fills"] = fills
    original_order = venues.data["trade/order"]
    if case in ("missing", "stamp"):

        def late_order(req):
            if req.url.params["instId"] in delayed:
                if case == "missing":
                    return response([])
                return response([dict(venues.orders[req.url.params["clOrdId"]], uTime="")])
            return original_order(req)

        venues.data["trade/order"] = late_order
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.three_minute(Event(), identity=identity, rolling=True)
        assert len(venues.posts) == 1
        clock[0] += 1000
        if case == "unsafe":
            venues.protection.clear()
        v = s.tick()
        assert v["pending"] and not v["fills"]
        if case == "identity":
            assert v["reviewRequired"]
            delayed.clear()
            assert s.tick()["reviewRequired"] and len(venues.posts) == 1
            return
        assert not v["reviewRequired"]
        if case == "unsafe":
            assert len(venues.posts) == 1 and not v["portfolio"]["checkingReceipt"]
            return
        if case in ("missing", "stamp"):
            note = v["portfolio"]["items"][0]["receiptDiagnostic"]
            assert note["faultKind"] == ("not_found" if case == "missing" else "validation")
        elif case == "clock":
            assert (
                v["portfolio"]["items"][0]["receiptDiagnostic"]["faultCheck"] == "receipt_fill_time"
            )
        else:
            assert v["portfolio"]["checkingReceipt"], v["portfolio"]
        if case == "parallel":
            assert len(venues.posts) == 2 and len(venues.positions) == 2
            assert all(x["receiptReserved"] for x in s.tick()["portfolio"]["items"])
            delayed.remove(ETH)
            one = s.tick()
            assert one["pending"] and len(one["fills"]) == 1
            assert [x["instId"] for x in one["portfolio"]["items"] if x["receiptReserved"]] == [BTC]
        if case == "pause":
            s.pause()
            delayed.clear()
            assert s.tick()["state"] == "paused" and len(venues.posts) == 1
            return
        if case == "restart":
            s.close()
            delayed.clear()
            with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as other:
                other.connect()
                assert other.tick()["state"] != "running" and len(venues.posts) == 1
            return
        delayed.clear()
        clock[0] += 3000
        v = s.tick()
        assert v["portfolio"]["verified"] and not v["reviewRequired"] and not v["pending"], v
        n = len(venues.posts)
        clock[0] += three.STEP
        v = s.tick()
        assert all(r["extensions"] == 1 for r in v["portfolio"]["items"])
        assert len(venues.posts) == n
        monkeypatch.setattr(three, "score", lambda *_: (0.50, 0))
        clock[0] += three.STEP
        v = s.tick()
        assert len(venues.posts) == 2 * n and v["pending"]
        delayed.update({BTC, ETH})
        clock[0] += 1000
        v = s.tick()
        assert v["pending"] and not v["reviewRequired"]
        delayed.clear()
        clock[0] += 4000
        v = s.tick()
        assert not v["pending"] and not v["reviewRequired"] and not v["portfolio"]["items"]
        assert v["state"] == "running" and v["portfolio"]["limit"] == 5
        assert len([x for x in records(pg_db[0]) if x["kind"] == "fill"]) == 2 * n
        assert (
            len(
                [
                    x
                    for x in records(pg_db[0])
                    if x.get("faultStage") == "receipt" and x.get("faultRecovered")
                ]
            )
            == 2 * n
        )
        monkeypatch.setattr(three, "score", lambda *_: (0.6, 0.7))
        clock[0] += three.STEP
        assert s.tick()["pending"] and len(venues.posts) == 2 * n + 1


@pytest.mark.postgres
@pytest.mark.parametrize("case", ["rollover", "edge", "unconfirmed", "skew"])
def test_minute_retry_scope(pg_db, venues, clock, tmp_path, monkeypatch, case):
    venues.products = venues.products[:1]
    origin = DemoAPI.research_minutes
    attempts = []

    def read(api, symbol, anchor):
        attempts.append(anchor)
        rows, received = origin(api, symbol, anchor)
        if case == "rollover" and len(attempts) == 1:
            clock[0] = anchor + three.BAR + 100
            raise adapter.bar_error("bar_rollover")
        if case == "skew":
            raise adapter.bar_error("bar_skew")
        if case == "unconfirmed":
            rows[0][8] = "0"
        return rows, received

    monkeypatch.setattr(DemoAPI, "research_minutes", read)
    if case == "edge":
        clock[0] = clock[0] // three.BAR * three.BAR + 59900
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        first = s.three_minute(Event())
        assert not venues.posts
        if case == "skew":
            assert first["threeScan"]["scanGaps"] == {"bar_skew": 1}
            assert first["fault"]["faultCheck"] == "bar_skew"
            return
        assert first["threeScan"]["scanVisited"] == 0
        clock[0] += 2000
        v = s.tick()
        if case == "unconfirmed":
            assert v["threeScan"]["scanGaps"] == {"unconfirmed": 1}
            s.tick()
            assert len(attempts) == 2 and not venues.posts
        else:
            assert len(attempts) == (1 if case == "edge" else 2)
            assert attempts[-1] == clock[0] // three.BAR * three.BAR
            assert v["threeScan"]["scanPredicted"] == len(venues.posts) == 1


def test_cash_plan_and_reserved_costs():
    funds = Funds(D(5000), D(3500), 100)
    held = Exposure(margin=D(900), notional=D(1500))
    pool, seat, left = portfolio.cash_plan(funds, held, 5)
    assert (pool, seat, left) == (3500, 700, D("2595.5"))
    assert portfolio.cash_plan(funds, held, 5, D(1200)) == (4400, 880, D("3495.5"))
    assert portfolio.cash_plan(Funds(D(5000), D(1400), 100), held, 5) == (1400, 280, D("495.5"))
    for extra in (
        Exposure(notional=D(1001), margin=D(100)),
        Exposure(notional=D(500), margin=D(699)),
    ):
        with pytest.raises(Rejected):
            portfolio.budget(funds, held, extra, slots=5, cash=True)
    with pytest.raises(Rejected):
        portfolio.budget(
            funds,
            Exposure(margin=D(3400), notional=D(3500)),
            Exposure(margin=D(95), notional=D(100)),
            slots=5,
            cash=True,
        )
    portfolio.budget(funds, held, Exposure(notional=D(500), margin=D(698)), slots=5, cash=True)
    with pytest.raises(Rejected):
        portfolio.budget(funds, held, Exposure(), slots=5)


@pytest.mark.postgres
@pytest.mark.parametrize("five", [True])
@pytest.mark.parametrize(
    "case",
    ["recover", "pause", "offset", "auth", "restart", "window", "timeout", "protection", "stale"],
)
def test_cash_and_clock_proof(pg_db, venues, clock, tmp_path, multi_catalog, five, case):
    identity = multi_catalog(3, 5)
    old = venues.transport.handler

    def deep(req):
        if req.url.path.endswith("/market/books"):
            return response(
                [
                    {
                        "asks": [["100.01", "5000", "0", "1"]],
                        "bids": [["99.99", "5000", "0", "1"]],
                        "ts": str(clock[0]),
                    }
                ]
            )
        return old(req)

    venues.transport.handler = deep
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        v = s.three_minute(Event(), identity=identity, target_percent=strategy.FULL, rolling=True)
        for _ in range(5):
            v = s.tick()
        book = v["portfolio"]
        assert len(venues.positions) == len(venues.protection) == 5, (
            v.get("fault"),
            v.get("experimentStatus"),
            v["threePoints"][:1],
        )
        assert D(book["grossLimit"]) / 4 < D(book["gross"]) <= D(book["grossLimit"])
        assert D(book["reservedMargin"]) + D(book["exitReserve"]) <= D(book["cashPool"])
        assert all(
            D(i["reservedMargin"]) + D(i["gross"]) * D(".003") <= D(book["cashPerSeat"])
            for i in book["items"]
        )
        api = s._binding.api
        if case == "restart":
            s.close()
            with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as other:
                restored = other.connect()
                assert (
                    restored["resumeExits"]
                    and restored["fullBudget"]
                    and restored["sizingSha256"] == strategy.CASH
                )
                other.tick()
                assert not other._active.is_set() and len(venues.posts) == 5
            return

        def slow(_):
            clock[0] += 2200
            return response([{"ts": str(clock[0] - 1100)}])

        api._reader._synced_at -= 55
        venues.data["public/time"] = slow
        if case in ("window", "offset"):
            venues.data["public/time"] = [
                {"ts": str(clock[0] + (30001 if case == "window" else 1200))}
            ]
        if case == "timeout":

            def slow_timeout(_):
                raise httpx.ReadTimeout("redacted")

            venues.data["public/time"] = slow_timeout
        v = s.tick()
        error = v["fault"]
        assert error["faultEndpoint"] == "TIME"
        if case in ("offset", "window"):
            if case == "offset":
                assert error["faultCheck"] == "clock_consensus" and api._write_hold
            else:
                assert error["faultCheck"] == "clock_window" and not api._running
            return
        if case == "timeout":
            assert error["faultKind"] == "timeout"
        else:
            assert (
                error["faultHTTP"] == 200
                and error["faultCheck"] == "clock_rtt"
                and error["faultRttMs"] == 2200
                and error["faultOffsetMs"] == 0
            )
        assert api._write_hold and api._running and v["recoveryChecks"] == 0
        venues.data["public/time"] = lambda _: response([{"ts": str(clock[0])}])
        assert s.tick()["recoveryChecks"] == 1 and api._write_hold
        if case == "pause":
            s.pause()
        if case == "auth":
            venues.data["account/config"] = [{}]
        if case == "protection":
            venues.protection.pop(ETH)
        if case == "stale":
            clock[0] += 91000
        v = s.tick()
        assert len(venues.posts) == 5
        if case in ("recover", "timeout"):
            assert (
                v["state"] == "running"
                and v["verified"]
                and v["fault"]["faultRecovered"]
                and not api._write_hold
            )
            clock[0] += three.STEP
            v = s.tick()
            assert len(venues.posts) == 5 and all(
                i["extensions"] == 1 for i in v["portfolio"]["items"]
            )
        else:
            assert not api._running and not s._active.is_set()


@pytest.mark.postgres
@pytest.mark.parametrize(
    "case", ["before_exit", "after_dispatch", "lookup", "protect", "expired_read"]
)
def test_clock_write_boundary(pg_db, venues, clock, tmp_path, case, monkeypatch):
    venues.products = venues.products[:1]
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        api = s._binding.api
        transport = venues.transport.handler

        def send(req):
            res = transport(req)
            if req.method == "POST":
                api._reader._synced_at -= 61
            return res

        if case == "after_dispatch":
            venues.transport.handler = send
        v = s.three_minute(Event())
        assert len(venues.posts) == 1
        if case == "after_dispatch":
            assert v["pending"] and api._unknown and v["reviewRequired"]
            assert v["fault"]["faultPending"] and v["fault"]["faultEndpoint"] == "PLACE"
            s.tick()
            assert len(venues.posts) == 1 and s.snapshot()["reviewRequired"]
            return

        def once(_):
            clock[0] += 2100
            venues.data["public/time"] = lambda _: response([{"ts": str(clock[0])}])
            return response([{"ts": str(clock[0] - 1050)}])

        if case == "lookup":
            api._reader._synced_at -= 55
            venues.data["public/time"] = once
            v = s.tick()
            assert v["pending"] and not v["reviewRequired"]
        v = s.tick()
        assert not v["pending"] and not v["reviewRequired"] and len(venues.posts) == 1
        if case == "lookup":
            return
        if case == "protect":
            venues.positions.clear()
            venues.protection.clear()

            def failed(_):
                raise httpx.ReadTimeout("sample")

            venues.data["trade/order-algo"] = failed
            v = s.tick()
            assert (
                not v["reviewRequired"]
                and v["fault"]["faultStage"] == "protect"
                and not v["portfolio"]["verified"]
            )
            assert s._state["book"] and len(venues.posts) == 1
            return
        if case == "expired_read":

            def expire(req):
                res = transport(req)
                if req.url.path.endswith("account/balance"):
                    api._reader._synced_at -= 61
                return res

            venues.transport.handler = expire
        else:
            clock[0] += three.STEP
            venues.data["public/time"] = once
        v = s.tick()
        assert not v["pending"] and v["recoveryChecks"] == 0 and api._write_hold, v.get("fault")
        venues.transport.handler = transport
        assert s.tick()["recoveryChecks"] == 1 and len(venues.posts) == 1
        v = s.tick()
        assert not api._write_hold and v["verified"]
        if case == "before_exit":
            monkeypatch.setattr(three, "score", lambda *_: (0.5, 0))
            assert len(venues.posts) == 2 and venues.posts[-1][1]["reduceOnly"]
            s.tick()
            assert not venues.positions and len(venues.posts) == 2
        else:
            assert len(venues.posts) == 1 and v["fault"]["faultSampleAgeMs"] >= 60000


@pytest.mark.parametrize("case", ["spec", "zero", "unconfirmed", "clock", "bad_format"])
def test_label_gap_classification(clock, case, monkeypatch):
    monkeypatch.setattr(three, "now_ms", lambda: clock[0])
    from types import SimpleNamespace

    from autosali.okx.features import MISMATCH

    t = clock[0] // three.BAR * three.BAR
    errors = []

    def read(symbol, at):
        if case == "spec":
            raise adapter.DemoError("validation", MISMATCH)
        if case == "clock":
            raise adapter.bar_error("bar_skew")
        rows = previous.minutes(t)
        if case == "zero":
            rows[4][5] = "0"
        if case == "unconfirmed":
            rows[4][8] = "0"
        if case == "bad_format":
            rows[4] = []
        return rows, clock[0]

    journal = SimpleNamespace(fixture=True)
    assert not list(
        three.closing_labels(
            SimpleNamespace(research_minutes=read),
            journal,
            clock[0],
            pending={BTC: [{"targetEnd": t}]},
            on_fault=lambda exc, stage: errors.append((exc.diagnostic, exc.market_symbol)),
        )
    )
    assert errors == (
        [("bar_skew", BTC)]
        if case == "clock"
        else [("bar_format", BTC)]
        if case == "bad_format"
        else []
    )


@pytest.mark.postgres
@pytest.mark.parametrize("five", [True])
@pytest.mark.parametrize("leverage,free", [(1, 5000), (3, 5000), (3, 1200)])
def test_cash_dynamic_five_slots(
    pg_db, venues, clock, tmp_path, multi_catalog, five, leverage, free
):
    # 直接走模拟传输，逐笔扣减可用资金、返回实际逐仓占用。按标记价 100 和面值 0.01 计。
    equity = D(5000)
    old = venues.transport.handler

    def send(req):
        if req.url.path.endswith("/market/books"):
            return response(
                [
                    {
                        "asks": [["100.01", "5000", "0", "1"]],
                        "bids": [["99.99", "5000", "0", "1"]],
                        "ts": str(clock[0]),
                    }
                ]
            )
        if req.url.path.endswith("/account/leverage-info"):
            return response(
                [
                    {
                        "instId": req.url.params["instId"],
                        "mgnMode": "isolated",
                        "posSide": "net",
                        "lever": str(leverage),
                    }
                ]
            )
        if req.url.path.endswith("/account/balance"):
            used = sum(D(row["margin"]) for row in venues.positions.values())
            return response(
                [
                    {
                        "details": [
                            dict(
                                DETAIL,
                                eq=format(equity, "f"),
                                availBal=format(min(free, equity) - used, "f"),
                                uTime=str(clock[0]),
                            )
                        ]
                    }
                ]
            )
        result = old(req)
        if req.method == "POST":
            for pos in venues.positions.values():
                pos["margin"] = format(abs(D(pos["pos"])) / leverage, "f")
        return result

    venues.transport.handler = send
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        v = s.three_minute(
            Event(),
            identity=multi_catalog(3, 5),
            target_percent=strategy.FULL,
            rolling=True,
            cost_aware=True,
            dynamic=True,
        )
        for _ in range(5):
            v = s.tick()
            b = v["portfolio"]
            assert D(b["cashRemaining"]) >= 0
            assert D(b["reservedMargin"]) + D(b["exitReserve"]) <= D(free)
        assert len(venues.posts) == len(venues.positions) == len(venues.protection) == 5, (
            v.get("fault"),
            v.get("experimentStatus"),
            v["threePoints"][:1],
        )
        assert {body["side"] for _, body in venues.posts} == {"buy", "sell"}
        assert D(b["cashPool"]) == free
        assert D(b["cashReserve"]) == D(b["gross"]) * D(".004")
        assert D(b["gross"]) <= 5000
        for leg in b["items"]:
            planned = D(leg["plannedNotional"])
            assert planned <= 1000 and leg["leverage"] == leverage
            assert D(leg["plannedMargin"]) + planned * D(".004") <= D(free) / 5
            if leverage == 3 and free == 5000:
                assert leg["sizeReason"] == "exposure"
        if leverage == 3 and free == 5000:
            assert 1660 < D(b["usedMargin"]) <= D(5000) / 3
        else:
            assert D(free) * D(".98") < D(b["usedMargin"]) < D(free)
        s.tick()
        assert len(venues.posts) == 5 and not v["pending"]

        if leverage == 3 and free == 5000:
            gross = D(b["gross"])
            assert gross <= D(5000) * portfolio.ENTRY_FACTOR
            before = dict(venues.protection)
            # 双向五仓，权益重新估值。与真实故障量级相同，不使用任何用户账单。
            equity = gross / D("1.00047")
            clock[0] += three.STEP
            live = s.tick()
            drift = live["portfolio"]
            assert drift["verified"] and drift["budgetState"] == "drift"
            assert D(drift["grossExcess"]) == gross - equity
            assert all(x["extensions"] == 1 for x in drift["items"])
            assert venues.protection == before and len(venues.posts) == 5
            # 只读慢采样后必须两次复核，名义轻微漂移不能升级为人工授权锁。
            api = s._binding.api
            api._reader._synced_at -= 55

            def slow(_):
                clock[0] += 2200
                return response([{"ts": str(clock[0] - 1100)}])

            venues.data["public/time"] = slow
            assert s.tick()["fault"]["faultCheck"] == "clock_rtt" and api._write_hold
            venues.data["public/time"] = lambda _: response([{"ts": str(clock[0])}])
            assert s.tick()["recoveryChecks"] == 1 and api._write_hold
            restored = s.tick()
            assert restored["verified"] and not api._write_hold and restored["state"] == "running"
            assert restored["portfolio"]["budgetState"] == "drift" and len(venues.posts) == 5
            equity = D(5050)
            normal = s.tick()["portfolio"]
            assert normal["budgetState"] == "open" and D(normal["grossExcess"]) == 0
            assert len(venues.posts) == 5
            # 显著超限只减一席。即便同轮其他四币复评，也不会把它们一并清空。
            equity = gross / D("1.006")
            clock[0] += three.STEP
            s.tick()
            assert len(venues.posts) == 6 and venues.posts[-1][1]["reduceOnly"]
            live = s.tick()
            assert len(venues.positions) == len(venues.protection) == 4
            assert live["portfolio"]["verified"] and all(
                x["extensions"] == 2 for x in live["portfolio"]["items"]
            )
            assert len(venues.posts) == 6
            # 盈利方向移动也可能拉大到原保护的损失，逐币上限不得用组合余量抵扣。
            coin = next(k for k, pos in venues.positions.items() if D(pos["pos"]) > 0)
            venues.positions[coin]["markPx"] = "101.5"
            s.tick()
            assert len(venues.posts) == 7 and venues.posts[-1][1]["instId"] == coin
            assert venues.posts[-1][1]["reduceOnly"] and len(venues.protection) == 3
            assert any("损失预算超限" in r.get("reason", "") for r in records(pg_db[0]))


def test_drift_is_never_entry_credit():
    funds = Funds(D(5000), D(3300), 1)
    own = Exposure(D(14), D(24), D("1000.47"), D(331))
    legs = {k: own for k in "ABCDE"}

    def plan():
        return portfolio._limits(funds, legs, cash=True, settled=D(1600))

    assert plan() == ("drift", {})
    with pytest.raises(Rejected):
        portfolio.budget(funds, own.scale(D(5)), Exposure(notional=D(1)), cash=True, slots=5)
    legs["A"] = Exposure(notional=D("1023.12"))
    assert plan() == ("drift", {})  # 5025 / 5000
    legs["A"] = Exposure(notional=D("1023.1201"))
    assert plan() == ("gross_cap", {"A": "gross_cap"})
    legs = {"A": Exposure(notional=D("1250.01"))}
    assert plan() == ("symbol_drift", {})
    legs["A"] = Exposure(notional=D("1256.26"))
    assert plan() == ("gross_cap", {"A": "gross_cap"})
    legs = {"A": Exposure(backup=D("50.01")), "B": Exposure(normal=D("25.01"))}
    assert plan() == ("risk_cap", {"A": "risk_cap", "B": "risk_cap"})
    legs = {"A": Exposure(margin=D(3300), notional=D(1000))}
    assert portfolio._limits(funds, legs, cash=True, settled=0)[0] == "available"
    legs = {"A": Exposure(margin=D(1251), notional=D(1000))}
    assert portfolio._limits(funds, legs, cash=False, settled=0)[0] == "margin_cap"
    low = Funds(D(5000), D(1499), 1)
    assert portfolio._limits(low, {"A": own}, cash=False, settled=0) == ("available", {})
    # 有空席仍按含手续费的动态余量与名义缓冲从严检查。
    held = Exposure(notional=D(3992), margin=D(1335))
    portfolio.budget(funds, held, Exposure(notional=D(998), margin=D(334)), slots=5, cash=True)
    with pytest.raises(Rejected):
        portfolio.budget(
            funds, held, Exposure(notional=D("998.001"), margin=D(334)), slots=5, cash=True
        )


@pytest.mark.postgres
@pytest.mark.parametrize("five", [True])
@pytest.mark.parametrize(
    "scenario", ["buffer", "cost", "stop", "weak", "five", "reverse", "unknown", "stale"]
)
def test_cost_portfolio(pg_db, venues, clock, tmp_path, multi_catalog, monkeypatch, five, scenario):
    identity = multi_catalog(3, 5)
    count = 5 if scenario == "five" else 1
    venues.products = venues.products[:count]
    score = [0.6, 0.5 if scenario == "cost" else 45.0]
    monkeypatch.setattr(
        three,
        "score",
        lambda m, t, c, v: (1 - score[0], -score[1]) if c[0] == "99.5" else tuple(score),
    )
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        live = s.three_minute(
            Event(), identity=identity, target_percent=10, rolling=True, cost_aware=True
        )
        assert live["reviewSha256"] == strategy.COST_REVIEW
        for i in range(count):
            live = s.tick()
        if scenario == "cost":
            assert (
                not venues.posts
                and live["account"]["costSkipped"] == 1
                and not s._binding.api._approved_entry
            )
            return
        assert len(venues.posts) == count
        assert live["account"]["openedLong"] + live["account"]["openedShort"] == count
        initial = dict(venues.protection)
        for i in range(2):
            score[:] = [0.499, -0.1]
            clock[0] += three.STEP
            s.tick()
            s.tick()
            assert venues.protection == initial and len(venues.posts) == count
        if scenario == "unknown":
            s.request_pause()
        if scenario == "stop":
            venues.protection.clear()
        if scenario == "stale":
            clock[0] += 31000
        if scenario == "reverse":
            score[:] = [0.46, -0.2]
        if scenario in ("five", "buffer"):
            score[:] = [0.58, 0.3]
        clock[0] += three.STEP
        s.tick()
        live = s.tick()
        if scenario in ("five", "buffer"):
            assert venues.protection == initial and len(venues.posts) == count
            assert all(x["extensions"] == 3 for x in live["portfolio"]["items"])
        elif scenario == "unknown":
            assert len(venues.posts) == count
        else:
            assert (
                not venues.positions
                and len(venues.posts) == 2
                and venues.posts[-1][1]["reduceOnly"]
            )
        rows = [r for r in records(pg_db[0]) if r.get("weakWindows")]
        assert len(rows) == 2 * count and all(r["reviewCode"] == "renew" for r in rows)


@pytest.mark.postgres
@pytest.mark.parametrize("five", [True])
@pytest.mark.parametrize("mode", ["strict", "trial", "stop", "unknown", "legacy", "inconsistent"])
def test_trial_portfolio(pg_db, venues, clock, tmp_path, multi_catalog, monkeypatch, five, mode):
    identity = multi_catalog(3, 5)
    score = [0.55, 0.05]
    monkeypatch.setattr(
        three,
        "score",
        lambda m, t, c, v: (round(1 - score[0], 4), -score[1]) if c[0] == "99.5" else tuple(score),
    )
    if mode == "unknown":
        venues.unknown = BTC
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        trial = mode not in ("strict", "legacy")
        live = s.three_minute(
            Event(),
            identity=identity,
            target_percent=10,
            rolling=True,
            cost_aware=mode != "legacy",
            trial=trial,
        )
        if mode == "legacy":
            assert live["reviewSha256"] == strategy.REVIEW
        else:
            assert live["reviewSha256"] == (
                strategy.TRIAL_REVIEW if trial else strategy.COST_REVIEW
            )

        def ticks():
            for _ in range(9):
                live = s.tick()
            return live

        live = ticks()
        if mode == "unknown":
            assert len(venues.posts) == 1 and not venues.positions
            return
        tape = [(0.499, -0.04), (0.5, 0), (0.55, 0.05), (0.46, -0.05)]
        if mode == "strict":
            assert not venues.posts and live["account"]["costSkipped"] == 5
            for signal in tape:
                score[:] = signal
                clock[0] += three.STEP
                assert ticks()["state"] == "running"
            assert not venues.posts and not venues.executions
            return
        assert len(venues.posts) == len(venues.protection) == 5
        assert live["account"]["costSkipped"] == 0
        assert {o["side"] for _, o in venues.posts} == {"buy", "sell"}
        alerts = [r for r in records(pg_db[0]) if "探索信号" in r.get("reason", "")]
        assert len(alerts) == (5 if trial else 0) and all(
            D(r["edgeAfterCostBps"]) < 0 for r in alerts
        )
        original = dict(venues.protection)
        if mode == "stop":
            venues.positions[BTC]["markPx"] = "98"
            ticks()
            assert len(venues.posts) == 6 and venues.posts[-1][1]["reduceOnly"]
            assert BTC not in venues.positions and len(venues.protection) == 4
            return
        if mode == "inconsistent":
            venues.positions[BTC]["pos"] = "390"
            ticks()
            assert len(venues.posts) == 5 and s.snapshot()["reviewRequired"]
            return
        for signal in tape[:-1]:
            score[:] = signal
            clock[0] += three.STEP
            ticks()
            if trial:
                assert venues.protection == original and len(venues.posts) == 5
        score[:] = tape[-1]
        clock[0] += three.STEP
        ticks()
        assert not venues.positions
        assert sum(D(o["fillPnl"]) for o in venues.executions.values()) == 0
        if not trial:
            assert len(venues.posts) == 20
            assert sum(D(o["fee"]) for o in venues.executions.values()) == D("-.020")
            return
        assert all(o["reduceOnly"] for _, o in venues.posts[5:])
        assert len(s._state["closedSeats"]) == 5
        clock[0] += three.STEP
        ticks()
        assert len(venues.posts) == 10
        assert sum(D(o["fee"]) for o in venues.executions.values()) == D("-.010")
        assert any("冷却六分钟" in r.get("reason", "") for r in records(pg_db[0]))
        clock[0] += 2 * three.STEP
        ticks()
        assert len(venues.posts) == 15 and len(venues.protection) == 5
        assert not s._state["closedSeats"]


@pytest.mark.postgres
@pytest.mark.parametrize("five", [True])
@pytest.mark.parametrize("trial", [True, False])
def test_trial_restart_does_not_change_mode(
    pg_db, venues, clock, tmp_path, multi_catalog, monkeypatch, five, trial
):
    identity = multi_catalog(3, 1)
    venues.products = venues.products[:1]
    score = [0.55, 35.0]
    monkeypatch.setattr(three, "score", lambda *args: tuple(score))
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        run = s.three_minute(Event(), identity=identity, rolling=True, cost_aware=True, trial=trial)
        s.tick()
        score[:] = [0.44, -35.0]
        clock[0] += three.STEP
        s.tick()
        s.tick()
        assert len(venues.posts) == 2 and not venues.positions
        s.pause()
    clock[0] += three.STEP
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as other:
        view = other.connect()
        assert view["state"] == "paused" and view["reviewSha256"] == run["reviewSha256"]
        assert len(venues.posts) == 2
        with pytest.raises(Rejected):
            other.three_minute(
                Event(), identity=identity, rolling=True, cost_aware=True, trial=not trial
            )
        if trial:
            assert other._state["restUntil"][BTC] > clock[0]
            other.three_minute(
                Event(), identity=identity, rolling=True, cost_aware=True, trial=True
            )
            other.tick()
            assert len(venues.posts) == 2


@pytest.mark.postgres
@pytest.mark.parametrize("five", [True])
@pytest.mark.parametrize("case", ["same", "other", "active_window", "unclaimed"])
@pytest.mark.parametrize("dynamic", [False, True])
def test_confirmed_end_new_session(
    pg_db, venues, clock, tmp_path, multi_catalog, five, case, dynamic
):
    conn = pg_db[0]
    products = venues.products
    if case == "other":
        venues.products = products[:1]
    n = len(venues.products)
    identity = multi_catalog(3, n)
    options = {"rolling": True, "cost_aware": True, "trial": not dynamic, "dynamic": dynamic}
    with closing(DemoSession(conn, KEYS, home=tmp_path)) as old:
        old.connect()
        initial = old.three_minute(Event(), identity=identity, target_percent=10, **options)
        for _ in range(n + 1):
            old.tick()
        assert len(venues.positions) == n
        sample = dict(venues.positions[BTC])
        assert old.finish()["state"] == "finishing"
        if case == "active_window":
            for pos in venues.positions.values():
                pos["markPx"] = "98" if D(pos["pos"]) > 0 else "102"
        else:
            clock[0] += three.STEP
        for _ in range(4):
            ended = old.tick()
            if ended["state"] == "ended":
                break
        assert ended["state"] == "ended" and not venues.positions and not venues.protection
        assert len(venues.posts) == 2 * n
        before = records(conn)
        checkpoint = records(conn, "demo_checkpoint")[-1]["state"]
        if dynamic:
            assert len(checkpoint["settledExits"]) == n
        else:
            assert len(checkpoint["restUntil"]) == len(checkpoint["closedSeats"]) == n
    clock[0] += 1500 if case == "active_window" else three.STEP
    if case == "other":
        venues.products = products[1:2]
    if case == "unclaimed":
        venues.positions[BTC] = sample
    with closing(DemoSession(conn, KEYS, home=tmp_path)) as new:
        ready = new.connect()
        if case == "unclaimed":
            assert not ready["canThree"] and ready["state"] == "blocked"
            with pytest.raises(Rejected):
                new.three_minute(Event(), identity=identity, **options)
            assert len(venues.posts) == 2 * n
            return
        assert ready["sessionId"] != initial["sessionId"] and ready["canThree"]
        assert not ready.get("strategy") and not ready.get("reviewSha256")
        assert "finishStartedAt" not in new._state and "finishCount" not in new._state
        live = new.three_minute(Event(), identity=multi_catalog(2, n), target_percent=5, **options)
        for _ in range(n + 1):
            live = new.tick()
        assert len(venues.positions) == n, [x.get("reason") for x in live["threePoints"]]
        assert not new._state.get("settledExits")
        assert not new._state.get("restUntil") and not new._state.get("closedSeats")
        assert live["notionalPercent"] == 5 and not live["reviewRequired"]
        assert live["strategy"] != initial["strategy"] and live["account"]["fillCount"] == n
        assert set(venues.positions) == {r["instId"] for r in venues.products}
        assert len({o["clOrdId"] for _, o in venues.posts}) == 3 * n
        assert records(conn)[: len(before)] == before
        if case == "active_window":
            predictions = [
                e
                for e in records(conn)
                if e.get("predictionKind") == "three_minute" and e.get("instId") == BTC
            ]
            assert (
                len(predictions) == 2
                and predictions[0]["forecastKeySha256"] == predictions[1]["forecastKeySha256"]
            )
            assert predictions[0]["decisionId"] != predictions[1]["decisionId"]
            assert predictions[0]["generatedAt"] < predictions[1]["generatedAt"]
        again = new.finish(immediate=True)
        assert again["finishElapsedMs"] == 0 and again["finishCount"] == n
        assert again["scanWaiting"] == []
        assert new._state["finishStartedAt"] == clock[0]


@pytest.mark.postgres
async def test_finder_fresh_session(pg_db, venues, clock, tmp_path, monkeypatch, keychain):
    monkeypatch.setattr(
        demo.DemoController, "_official", staticmethod(lambda v: v["source"] == "fixture")
    )
    monkeypatch.setattr(demo, "PERIOD", 0.1)
    venues.products = venues.products[:2]
    async with socket(pg_db, tmp_path, monkeypatch) as request:

        async def launch(ready):
            opts = {
                "op": "demoThree",
                "revision": ready["revision"],
                "model": three.MODEL,
                "confirmed": True,
                "contract": strategy.CONTRACT,
                "reviewSha256": strategy.TRIAL_REVIEW,
            }
            assert (await request(**opts))["ok"]
            assert not (await request(**opts))["ok"]
            async with asyncio.timeout(6):
                while True:
                    view = await settled(request)
                    if not view["pending"] and len(view["account"]["positions"]) == 2:
                        return view
                    await asyncio.sleep(0.02)

        assert (await request(**CONFIG, revision=(await settled(request))["revision"]))["ok"]
        old = await launch(await settled(request))
        assert (await request(op="demoEnd", confirmed=True, revision=old["revision"]))["ok"]
        clock[0] += three.STEP
        ended = await settled(request)
        assert ended["state"] == "ended" and len(venues.posts) == 4
        clock[0] += 1000
        assert (await request(op="demoVerify", revision=ended["revision"]))["ok"]
        ready = await settled(request)
        assert ready["sessionId"] != old["sessionId"] and not ready["hasPosition"]
        assert len(venues.posts) == 4
        current = await launch(ready)
        assert current["account"]["openedShort"] == current["account"]["openedLong"] == 1
        assert len(venues.posts) == 6 and len(venues.orders) == 6 and len(venues.protection) == 2
        for run, number in [(old, 4), (current, 2)]:
            page = await request(op="demoObserve", sessionId=run["sessionId"], export={})
            events = [json.loads(line) for line in page["observation"]["export"]["lines"]]
            assert sum(e["kind"] == "fill" for e in events) == number
            redacted(events)


@pytest.mark.postgres
@pytest.mark.parametrize("state", ["blocked", "recovering"])
def test_three_interrupted_empty_keeps_original_window(
    pg_db, venues, clock, tmp_path, monkeypatch, state
):
    # 先按原读取器核验真实包，再注入故障场景信号，避免改变校验向量。
    verified = three.load(tmp_path)
    monkeypatch.setattr(three, "load", lambda _: verified)
    monkeypatch.setattr(three, "score", lambda *a: (0.50, 0))
    venues.products = venues.products[:1]
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        started = s.three_minute(Event(), rolling=True, cost_aware=True, trial=True)
        s._status(state, "模拟中断")
        s._release()
    clock[0] += 1000
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as new:
        check = new.connect()
        assert check["state"] == "paused" and check["sessionId"] == started["sessionId"]
        assert check["reviewSha256"] == strategy.TRIAL_REVIEW
        assert not new._active.is_set() and not venues.posts
        monkeypatch.setattr(three, "score", lambda *a: (0.62, 1))
        view = new.three_minute(Event(), rolling=True, cost_aware=True, trial=True)
        assert view["threePoints"][0]["reused"] and not venues.posts


@pytest.mark.postgres
@pytest.mark.parametrize(
    "case",
    [
        "other",
        "weak",
        "strong",
        "twice",
        "stop",
        "unknown",
        "expired",
        "pause",
        "restart",
        "old_weak",
        "old_other",
    ],
)
@pytest.mark.parametrize("five", [True])
def test_dynamic_slot(pg_db, venues, clock, tmp_path, multi_catalog, monkeypatch, case, five):
    identity = multi_catalog(3, 1)
    eth = case in ("other", "expired", "old_other")
    old = case.startswith("old_")
    venues.products = venues.products[: 2 if eth else 1]
    score = [0.65, 0.1]
    monkeypatch.setattr(
        three,
        "score",
        lambda m, t, c, v: (
            (0.50, 0)
            if c[0] == "99.5" and score[0] > 0.5
            else (0.42, -0.1)
            if c[0] == "99.5"
            else tuple(score)
        ),
    )
    options = {
        "identity": identity,
        "rolling": True,
        "cost_aware": True,
        "dynamic": not old,
        "trial": old,
    }
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        if case == "unknown":
            venues.unknown = BTC
        live = s.three_minute(Event(), **options)
        assert live["reviewSha256"] == (strategy.TRIAL_REVIEW if old else strategy.DYNAMIC_REVIEW)
        s.tick()
        assert len(venues.posts) == 1
        if case == "unknown":
            clock[0] += three.STEP
            s.tick()
            assert (
                not venues.positions and not s._state.get("settledExits") and len(venues.posts) == 1
            )
            return
        assert BTC in venues.protection
        if case == "stop":
            venues.positions[BTC]["markPx"] = "98"
        else:
            score[:] = [0.44, -25.0 if case == "twice" else -0.1]
            clock[0] += three.STEP
        s.tick()
        assert len(venues.posts) == 2 and venues.posts[-1][1]["reduceOnly"]
        assert not s._state.get("settledExits")
        if case == "expired":
            clock[0] += three.BAR
        s.tick()
        s.tick()
        if old:
            assert len(venues.posts) == 2 and not venues.positions
            if eth:
                return
            for _ in range(3):
                clock[0] += three.STEP
                s.tick()
                s.tick()
            assert len(venues.posts) == 3 and BTC in venues.positions
            assert sum(D(o["fee"]) for o in venues.executions.values()) == D("-.003")
            return
        assert BTC in s._state["settledExits"] and not s._state.get("closedSeats")
        if case == "restart":
            s.pause()
            s.close()
            clock[0] += three.STEP
            with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as resumed:
                view = resumed.connect()
                assert view["state"] == "paused" and view["sessionId"] == live["sessionId"]
                assert not resumed._active.is_set()
                with pytest.raises(Rejected):
                    resumed.three_minute(Event(), **{**options, "dynamic": False, "trial": True})
                resumed.three_minute(Event(), **options)
                resumed.tick()
                assert len(venues.posts) == 2 and BTC in resumed._state["settledExits"]
            return
        if eth:
            assert len(venues.posts) == (2 if case == "expired" else 3)
            assert set(venues.positions) == (set() if case == "expired" else {ETH})
            if case == "other":
                assert venues.posts[-1][1]["side"] == "sell"
                assert len(venues.protection) == 1
            return
        assert len(venues.posts) == 2
        if case == "pause":
            s.pause()
        if case == "strong" or case == "pause":
            score[:] = [0.4, -40.0]
        clock[0] += three.STEP
        for _ in range(3):
            s.tick()
        if case == "strong":
            assert len(venues.posts) == 3 and venues.posts[-1][1]["side"] == "sell"
            assert len(venues.protection) == 1
            from autosali.control import demo_observe, demo_research

            row = next(r for r in records(pg_db[0]) if D(r.get("reentryGainBps", "0")) > 39)
            exported = demo_research.record(pg_db[0], 7, clock[0], row, clock[0])[0]
            assert exported["reentryGainBps"] == row["reentryGainBps"]
            assert exported["exitProjectionBps"] == row["exitProjectionBps"]
            assert exported["reviewSha256"] == strategy.DYNAMIC_REVIEW
            assert "较退出时" in str(demo_observe._event(7, clock[0], row))
            return
        assert not venues.positions and len(venues.posts) == 2
        if case == "pause":
            return
        clock[0] += three.STEP
        for _ in range(3):
            s.tick()
        if case == "twice":
            assert len(venues.posts) == 3 and len(venues.protection) == 1
            assert any(r.get("priorProjectionBps") for r in records(pg_db[0]))
            return
        clock[0] += three.STEP
        s.tick()
        s.tick()
        assert len(venues.posts) == 2 and not venues.positions
        assert sum(D(o["fee"]) for o in venues.executions.values()) == D("-.002")
        assert any("本币重入收益" in r.get("reason", "") for r in records(pg_db[0]))


@pytest.mark.postgres
@pytest.mark.parametrize(
    "case",
    [
        "pending",
        "timeout",
        "closing",
        "closing_pending",
        "changed_after_retry",
        "changed",
        "risk",
        "identity",
        "pause",
        "restart",
        "long",
        "long_finish",
        "position_timeout",
        "partial",
        "repeated",
    ],
)
def test_algo_read_recovery(pg_db, venues, clock, tmp_path, case):
    venues.products = venues.products[:1]
    old = venues.transport.handler
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        session = s.three_minute(Event(), rolling=True)
        sid = session["sessionId"]
        api = s._binding.api
        assert session["pending"]
        pending = case not in ("timeout", "closing", "long_finish")
        if not pending or case == "closing_pending":
            s.tick()
        if case == "closing_pending":
            clock[0] += three.STEP
            assert s.finish()["pending"] and len(venues.posts) == 2
        count = len(venues.posts)
        code = "51054" if case in ("timeout", "closing", "long_finish") else "51290"

        def down(req):
            if case == "position_timeout" and req.url.path.endswith("/account/positions"):
                raise httpx.ReadTimeout("fixture")
            if req.url.path.endswith("/trade/orders-algo-pending"):
                return response([], code=code, msg="sensitive-fixture")
            return old(req)

        venues.transport.handler = down
        closing_run = case in ("closing", "closing_pending", "long_finish")
        for i in range(2):
            view = s.finish() if case in ("closing", "long_finish") and i == 0 else s.tick()
            assert not view["verified"] and not view["reviewRequired"] and api._write_hold
            assert view["state"] == ("finishing" if closing_run else "running")
            assert view["fault"]["faultPending"] == pending and view["fault"]["faultCount"] == i + 1
            if case != "position_timeout":
                assert (
                    view["fault"]["faultEndpoint"] == "ALGOS" and view["fault"]["faultHTTP"] == 200
                )
                assert view["fault"]["faultCode"] == code
                assert view["fault"]["faultKind"] == ("timeout" if code == "51054" else "network")
            assert len(venues.posts) == count
            clock[0] += 3000
        if case in ("long", "long_finish"):
            clock[0] += 91000
            view = s.tick()
            assert view["canRecover"] and not api._running and not view["verified"]
            assert view["fault"]["faultCode"] == code
            assert view["state"] == ("finishing" if closing_run else "blocked")
            venues.transport.handler = old
            assert s.tick()["canRecover"] and not api._running
            with pytest.raises(Rejected):
                s.recover()
            v = s.recover(confirmed=True)
        elif case == "pause":
            s.pause()
            venues.transport.handler = old
            s.tick()
            assert (
                not api._running and not s.snapshot().get("canRecover") and len(venues.posts) == 1
            )
            with pytest.raises(Rejected):
                s.recover(confirmed=True)
            return
        elif case == "restart":
            s.close()
            venues.transport.handler = old
            with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as resumed:
                assert not resumed.connect().get("canRecover")
                assert not resumed._active.is_set() and len(venues.posts) == 1
            return
        else:
            venues.transport.handler = old
            v = s.tick()
        assert v["recoveryChecks"] == 1 and api._write_hold and len(venues.posts) == count
        if case in ("repeated", "changed_after_retry"):
            venues.transport.handler = down
            assert s.tick()["recoveryChecks"] == 0
            venues.transport.handler = old
            if case == "changed_after_retry":
                next(iter(venues.executions.values()))["fee"] = "-0.002"
                v = s.tick()
                assert not v["verified"] and not api._running and not v.get("canRecover")
                assert len(venues.posts) == count
                return
            assert s.tick()["recoveryChecks"] == 1
        if case == "partial":
            venues.data["trade/fills"] = []
            assert s.tick()["recoveryChecks"] == 0 and len(venues.posts) == 1
            assert not s.snapshot()["verified"] and api._write_hold
            return
        if case == "changed":
            next(iter(venues.executions.values()))["fee"] = "-0.002"
        if case == "risk":
            venues.protection.clear()
        if case == "identity":
            venues.data["account/config"] = [{}]
        v = s.tick()
        if case in ("identity", "risk", "changed"):
            assert not v["verified"] and not api._running and not v.get("canRecover")
            assert len(venues.posts) == count
            return
        if case == "closing_pending":
            assert v["state"] == "ended" and not venues.positions
        else:
            assert v["state"] == ("finishing" if closing_run else "running") and v["verified"]
            assert not api._write_hold and api._exits_only == closing_run
            assert len(venues.protection) == 1 and v["portfolio"]["verified"]
        assert v["sessionId"] == sid and not v["pending"] and v["fault"]["faultRecovered"]
        assert len(venues.posts) == count
        if case in ("closing", "long_finish"):
            clock[0] += three.STEP
            s.tick()
            assert s.tick()["state"] == "ended"
            assert len(venues.posts) == 2 and venues.posts[-1][1]["reduceOnly"]
        rows = records(pg_db[0])
        assert len([r for r in rows if r["kind"] == "fill"]) == len(venues.posts)
        assert "sensitive-fixture" not in str(rows)


@pytest.mark.postgres
async def test_finder_confirm_read_recovery(pg_db, venues, clock, monkeypatch, tmp_path, keychain):
    monkeypatch.setattr(
        demo.DemoController, "_official", staticmethod(lambda v: v["source"] == "fixture")
    )
    monkeypatch.setattr(demo, "PERIOD", 0.1)
    venues.products = venues.products[:1]
    old = venues.transport.handler
    async with socket(pg_db, tmp_path, monkeypatch) as request:

        async def wait_for(predicate):
            async with asyncio.timeout(8):
                while True:
                    view = (await request(op="snapshot"))["data"]["demo"]
                    if predicate(view):
                        return view
                    await asyncio.sleep(0.025)

        assert (await request(**CONFIG, revision=(await settled(request))["revision"]))["ok"]
        assert (
            await request(
                op="demoThree",
                confirmed=True,
                model=three.MODEL,
                revision=(await settled(request))["revision"],
                contract=strategy.CONTRACT,
                reviewSha256=strategy.DYNAMIC_REVIEW,
            )
        )["ok"]
        live = await wait_for(
            lambda v: v["state"] == "running" and not v["pending"] and v["hasPosition"]
        )
        assert len(venues.posts) == 1

        def missing(req):
            if req.url.path.endswith("/trade/orders-algo-pending"):
                return response([], code="51290")
            return old(req)

        venues.transport.handler = missing
        warning = await wait_for(lambda v: v.get("recoveryChecks") == 0)
        assert warning["fault"]["faultEndpoint"] == "ALGOS"
        assert not (await request(op="demoRecover", revision=warning["revision"], confirmed=True))[
            "ok"
        ]
        clock[0] += 91000
        blocked = await wait_for(lambda v: v.get("canRecover"))
        assert blocked["state"] == "blocked" and blocked["configured"] and not blocked["verified"]
        assert not (await request(op="demoRecover", revision=live["revision"], confirmed=True))[
            "ok"
        ]
        assert not (await request(op="demoRecover", revision=blocked["revision"], confirmed=False))[
            "ok"
        ]
        venues.transport.handler = old
        command = {"op": "demoRecover", "revision": blocked["revision"], "confirmed": True}
        assert (await request(**command))["ok"]
        assert not (await request(**command))["ok"]
        restored = await wait_for(lambda v: v["verified"] and v["state"] == "running")
        assert restored["fault"]["faultRecovered"] and restored["sessionId"] == live["sessionId"]
        assert restored["portfolio"]["verified"] and len(venues.posts) == 1
        assert (await request(op="demoEnd", revision=restored["revision"], confirmed=True))["ok"]
        clock[0] += three.STEP
        await wait_for(lambda v: v["state"] == "ended")
        assert len(venues.posts) == 2 and venues.posts[-1][1]["reduceOnly"]


@pytest.mark.postgres
def test_research_projection_is_one_way(pg_db, venues, clock, tmp_path):
    from autosali.provmo3m.bridge import Bridge
    from autosali.provmo3m.capture import Recorder
    from autosali.provmo3m.tape import Tape, database

    recorder = Recorder(tmp_path, {})
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        # 内存适配器不启动联网采集，只在测试中连接本机单向队列。
        s._research = s._binding.api._research_record = recorder
        s.three_minute(Event())
        for _ in range(4):
            for row in venues.executions.values():
                row["execType"] = "T"
            s.tick()
        assert len(venues.posts) == len(venues.positions) == 3
        assert not recorder.worker.is_alive()
    with closing(database(tmp_path, True)) as db:
        tape = Tape(db, recorder.books, {}, clock=lambda: clock[0], mode="replay")
        bridge = Bridge(tape)
        while not recorder.q.empty():
            recorder.consume(tape, bridge, recorder.q.get())
        items = [
            json.loads(x[0]) for x in db.execute("SELECT body FROM event WHERE kind='execution'")
        ]
        fills = [x for x in items if x["event"] == "fill"]
        assert len(fills) == 3 and all(f["liquidity"] == "taker" for f in fills)
        assert all(f["decisionMidPx"] and f["midSlippageBps"] is not None for f in fills)
        assert all(x["orderId"] not in venues.orders for x in items)
        assert not db.execute("SELECT count(*) FROM event WHERE kind='prediction'").fetchone()[0]


@pytest.mark.postgres
@pytest.mark.parametrize("five", ["exits"])
@pytest.mark.parametrize("preset", range(4))
@pytest.mark.parametrize("profit", [True, False])
def test_portfolio_exits(
    pg_db, venues, clock, tmp_path, multi_catalog, monkeypatch, five, preset, profit
):
    identity = multi_catalog(preset, 5)
    venues.products = venues.products[:2]
    monkeypatch.setattr(
        three, "score", lambda m, t, c, v: (0.375, -45) if c[0] == "99.5" else (0.625, 45)
    )
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as session:
        session.connect()
        session.three_minute(
            Event(), identity=identity, target_percent=10, rolling=True, cost_aware=True
        )
        session.tick()
        live = session.tick()
        assert len(venues.posts) == 2 and len(venues.positions) == 2
        rule = live["strategy"]["rule"]
        move = D(rule["takeProfitBps"] if profit else -rule["stopLossBps"]) / 100
        assert {D(pos["pos"]) > 0 for pos in venues.positions.values()} == {False, True}
        multi_catalog((preset + 1) % 4, 1)
        for pos in venues.positions.values():
            sign = 1 if D(pos["pos"]) > 0 else -1
            pos["markPx"] = str(100 + sign * (move - (D(".0001") if profit else D("-.0001"))))
        session.tick()
        assert len(venues.posts) == 2
        for pos in venues.positions.values():
            pos["markPx"] = str(100 + (move if D(pos["pos"]) > 0 else -move))
        if preset == 3:
            clock[0] += three.STEP
        session.tick()
        assert len(venues.posts) == 4 and all(o["reduceOnly"] for _, o in venues.posts[2:])
        assert {o["instId"] for _, o in venues.posts[2:]} == {BTC, ETH}
        reason = "策略止盈" if profit else "策略止损"
        assert sum(reason in str(e.get("reason")) for e in records(pg_db[0])) == 2
        session.tick()
        assert len([o for _, o in venues.posts if o["reduceOnly"]]) == 2


@pytest.mark.postgres
@pytest.mark.parametrize("five", ["exits"])
def test_exit_one_leg_only(pg_db, venues, clock, tmp_path, multi_catalog, monkeypatch, five):
    identity = multi_catalog(1, 5)
    venues.products = venues.products[:2]
    monkeypatch.setattr(
        three, "score", lambda m, t, c, v: (0.375, -45) if c[0] == "99.5" else (0.625, 45)
    )
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as session:
        session.connect()
        session.three_minute(Event(), identity=identity, target_percent=10, rolling=True)
        session.tick()
        session.tick()
        assert set(venues.positions) == {BTC, ETH}
        other = dict(venues.protection[ETH])
        btc = venues.positions[BTC]
        btc["markPx"] = "100.8" if D(btc["pos"]) > 0 else "99.2"
        account = session._read_account()
        with pytest.raises(portfolio.PortfolioCheck, match="策略退出线"):
            portfolio.validate(
                account, session._state["book"], clock[0], limit=5, strategy=session._strategy
            )
        session.tick()
        session.tick()
        assert set(venues.positions) == {ETH} and venues.protection[ETH] == other
        assert len(venues.posts) == 3
        assert venues.posts[-1][1]["reduceOnly"] and venues.posts[-1][1]["instId"] == BTC


@pytest.mark.postgres
@pytest.mark.parametrize("five", [True])
@pytest.mark.parametrize(
    "case",
    [
        "speed",
        "legacy",
        "missing",
        "restart",
        "late",
        "identity",
        "drift",
        "lost_ack",
        "mismatch",
        "manual",
        "read_loss",
        "read_auth",
    ],
)
def test_finish_wave(pg_db, venues, clock, tmp_path, multi_catalog, monkeypatch, five, case):
    import time
    from threading import Barrier

    venues.products = venues.products[:4]
    identity = multi_catalog(3, 4)
    monkeypatch.setattr(three, "score", lambda *_: (0.375, -45.0))
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.three_minute(Event(), identity=identity)
        for _ in range(3):
            s.tick()
        assert len(venues.positions) == len(venues.protection) == 4
        last = venues.posts[-1][1]["instId"]
        assert all(r["side"] == "sell" for _, r in venues.posts)
        old = venues.transport.handler
        group = Barrier(4, timeout=3)
        seen = []

        def await_reply(req):
            if (
                req.method == "GET"
                and req.url.path.endswith(("/trade/order", "/trade/fills"))
                and case in ("legacy", "speed")
            ):
                time.sleep(0.04)
            return old(req)

        def handler(req):
            if req.method == "POST":
                body = json.loads(req.content)
                assert body["reduceOnly"] is True and body["side"] == "buy"
                seen.append(body["instId"])
                if case == "speed":
                    group.wait()
                if case in ("legacy", "speed"):
                    time.sleep(0.04)
                result = old(req)
                if case == "lost_ack" and body["instId"] == last:
                    venues.hide.add(last)
                    raise httpx.ReadTimeout("fixture")
                return result
            if (
                case in ("read_auth", "read_loss")
                and len(seen) == 4
                and req.url.path.endswith("/trade/order")
                and req.url.params["instId"] == last
            ):
                if case == "read_auth":
                    return response([], code="50111")
                raise httpx.ReadTimeout("fixture")
            if (
                case == "late"
                and req.url.path.endswith("/trade/order")
                and req.url.params["instId"] == last
                and "ordId" not in req.url.params
            ):
                return response([], code="51603")
            return await_reply(req)

        venues.transport.handler = handler
        if case in ("missing", "restart", "manual"):
            venues.hide.add(last)
        if case == "mismatch":
            venues.positions[BTC]["avgPx"] = "101"
        if case == "identity":
            venues.data["account/config"] = [{}]
        if case == "drift":
            venues.data["account/balance"] = [{"details": [DETAIL], "uTime": str(clock[0] + 200)}]
        if case == "missing":

            def down(req):
                if req.url.path.endswith("/trade/orders-algo-pending"):
                    raise httpx.ReadTimeout("fixture")
                return handler(req)

            venues.transport.handler = down
        initial = clock[0]
        deadline = max(
            (item.get("pending") or item["holding"])["exitAt"] for item in s._state["book"].values()
        )
        start = time.monotonic()
        view = s.finish(immediate=case != "legacy")
        if case == "identity":
            assert not seen and not view["verified"] and not s._active.is_set()
            assert not view["pending"]
            return
        if case in ("drift", "missing"):
            assert view["recoveryChecks"] == 0 and not seen
            venues.transport.handler = handler
            venues.data["account/balance"] = [{"details": [DETAIL]}]
            assert s.tick()["recoveryChecks"] == 1 and not seen
            view = s.tick()
            assert view["verified"] and view["fault"]["faultRecovered"]
        if case == "legacy":
            assert not seen
            clock[0] = deadline
            s.tick()
        if case in ("read_auth", "read_loss"):
            check = s.tick()
            assert len(seen) == 4 and check["finishing"]
            if case == "read_auth":
                assert not check["verified"] and not s._active.is_set()
                return
            assert check["verified"] and not check["reviewRequired"]
            assert check["finishRemaining"] == check["finishIsolated"] == [last]
            venues.transport.handler = old
            clock[0] += 2000
        if case == "manual":
            assert s.pause()["resumeExits"]
            venues.hide.clear()
            clock[0] += 5000
            assert s.tick()["resumeExits"] and len(seen) == 3
            s.three_minute(Event(), fast_finish=True)
        if case in ("restart", "missing", "mismatch"):
            pending = BTC if case == "mismatch" else last
            assert len(seen) == 3 and pending not in seen, view.get("fault")
            assert set(venues.positions) == set(venues.protection) == {pending}
            for _ in range(4):
                clock[0] += 1000
                view = s.tick()
                assert view["finishing"] and view["finishIsolated"] == [pending] and len(seen) == 3
            if case == "mismatch":
                return
            if case == "restart":
                s.close()
                with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as other:
                    assert other.connect()["resumeExits"]
                    venues.hide.clear()
                    assert other.tick()["resumeExits"] and len(seen) == 3
                    other.three_minute(Event(), fast_finish=True)
                    assert other.tick()["state"] == "ended"
                    assert len(set(seen)) == len(seen) == 4
                return
            venues.hide.clear()
            clock[0] += 8100
            s.tick()
        if case == "lost_ack":
            assert not venues.positions and len(seen) == 4
            for _ in range(3):
                clock[0] += 2000
                assert s.tick()["finishing"] and len(seen) == 4
            venues.hide.clear()
            clock[0] += 8100
        done = s.tick()
        if case in ("legacy", "speed"):
            print(
                "finish wave",
                case,
                round(time.monotonic() - start, 3),
                "s, simulated wait",
                clock[0] - initial,
            )
        assert done["state"] == "ended" and not venues.positions and not venues.protection, (
            done.get("fault"),
            done.get("finishIsolated"),
            seen,
        )
        assert len(set(seen)) == len(seen) == 4
        if case == "speed":
            assert done["finishCount"] == 4 and done["finishRemaining"] == []
            measured = done["finishElapsedMs"]
            clock[0] += 100000
            assert s.snapshot()["finishElapsedMs"] == measured
        assert not s._receipt_faults
        assert len([e for e in records(pg_db[0]) if e["kind"] == "fill"]) == 8


@pytest.mark.postgres
@pytest.mark.parametrize("five", [True])
@pytest.mark.parametrize("offset", [0, 4276, -4106])
async def test_finder_finish_now(
    pg_db, venues, clock, tmp_path, multi_catalog, monkeypatch, five, keychain, offset
):
    from autosali import demo_session
    from autosali.okx.wire import iso_utc

    clock[0] = clock[0] // three.BAR * three.BAR + 2000

    def wall():
        return clock[0] - offset

    for module in (demo_session, adapter, three, demo):
        monkeypatch.setattr(module, "now_ms", wall)
    old = venues.transport.handler

    def verify_stamp(req):
        if "ok-access-timestamp" in req.headers:
            assert req.headers["ok-access-timestamp"] == iso_utc(clock[0])
        return old(req)

    venues.transport.handler = verify_stamp
    venues.data["account/balance"] = [
        {"uTime": str(clock[0]), "details": [dict(DETAIL, uTime=str(clock[0]))]}
    ]
    venues.products = venues.products[:4]
    identity = multi_catalog(3, 4)
    monkeypatch.setattr(three, "score", lambda *_: (0.375, -45.0))
    monkeypatch.setattr(
        demo.DemoController, "_official", staticmethod(lambda v: v["source"] == "fixture")
    )
    monkeypatch.setattr(demo, "PERIOD", 0.1)
    async with socket(pg_db, tmp_path, monkeypatch) as request:
        assert (await request(**CONFIG, revision=(await settled(request))["revision"]))["ok"]
        command = dict(
            op="demoThree",
            model=three.MODEL,
            confirmed=True,
            revision=(await settled(request))["revision"],
            contract=strategy.FIVE,
            **identity,
        )
        assert not (await request(**command, finishNow=True))["ok"]
        assert (await request(**command))["ok"]
        async with asyncio.timeout(8):
            while True:
                view = await settled(request)
                if not view["pending"] and len(view["account"]["positions"]) == 4:
                    break
                await asyncio.sleep(0.02)
        assert view["serverOffsetMs"] == offset and view["lastAccountAt"] == clock[0]
        assert all(row["generatedAt"] == clock[0] for row in view["threePoints"])
        initial = clock[0]
        finish = {"op": "demoEnd", "revision": view["revision"], "confirmed": True}
        for value in (1, "true", False, None):
            assert not (await request(**finish, finishNow=value))["ok"]
        assert (await request(**finish, finishNow=True))["ok"]
        assert not (await request(**finish, finishNow=True))["ok"]
        done = await settled(request)
        assert done["state"] == "ended" and clock[0] == initial
        assert not venues.positions and not venues.protection and len(venues.posts) == 8
        assert all(b["reduceOnly"] for _, b in venues.posts[4:])


@pytest.mark.parametrize(
    "case", ["during", "drift", "future", "rtt", "rollover", "seconds", "position", "order", "algo"]
)
def test_demo_response_clock(venues, clock, case):
    clock[0] = clock[0] // three.BAR * three.BAR + 59000
    t = clock[0]
    with venues.api() as api:
        api.verify()
        before = venues.paths.count("public/time")
        if case == "during":

            def changed(_):
                clock[0] += 1600
                return response(
                    [{"uTime": str(t + 1400), "details": [dict(DETAIL, uTime=str(t + 1350))]}]
                )

            venues.data["account/balance"] = changed
            assert api.balance()["observedAt"] == t + 1600
            assert venues.paths.count("public/time") == before
        elif case == "rollover":

            def crossed(_):
                clock[0] += 1400
                return response([])

            venues.data["market/history-candles"] = crossed
            old = venues.transport.handler
            venues.transport.handler = lambda req: (
                crossed(req) if req.url.path.endswith("/history-candles") else old(req)
            )
            with pytest.raises(adapter.DemoError) as exc:
                api.research_minutes(BTC, t // three.BAR * three.BAR)
            assert exc.value.diagnostic == "bar_rollover"
        else:
            venues.data["public/time"] = [{"ts": str(t + 650)}]
            venues.data["account/balance"] = [{"uTime": str(t + 500), "details": [DETAIL]}]
            if case == "drift":
                assert api.balance()["observedAt"] == t + 650
            elif case == "position":
                venues.positions[BTC] = {
                    "instId": BTC,
                    "instType": "SWAP",
                    "mgnMode": "isolated",
                    "posSide": "net",
                    "pos": "-2",
                    "uTime": str(t + 500),
                }
                assert api.positions()[0]["observedAt"] == t + 650
            elif case == "order":
                assert (
                    api.receipt_clock({"uTime": str(t + 500)}, [{"fillTime": str(t + 550)}])
                    == t + 650
                )
            elif case == "algo":
                venues.protection[BTC] = {
                    "instId": BTC,
                    "instType": "SWAP",
                    "algoId": "45",
                    "uTime": str(t + 500),
                }
                assert api.stops()[0]["observedAt"] == t + 650
            else:
                if case == "rtt":

                    def slow(_):
                        clock[0] += 2200
                        return response([{"ts": str(t + 1100)}])

                    venues.data["public/time"] = slow
                elif case == "seconds":
                    venues.data["account/balance"][0]["uTime"] = str(t // 1000)
                else:
                    venues.data["account/balance"][0]["uTime"] = str(t + 2500)
                with pytest.raises(adapter.DemoError) as exc:
                    api.balance()
                assert (
                    exc.value.diagnostic
                    == {
                        "future": "time_account_future",
                        "rtt": "clock_rtt",
                        "seconds": "time_account_invalid",
                    }[case]
                )
                assert exc.value.demo_trace[0] == ("TIME" if case == "rtt" else "BALANCE")
            assert venues.paths.count("public/time") == before + (
                0 if case == "seconds" else 1 if case == "rtt" else 3
            )
        assert not venues.posts


@pytest.mark.postgres
def test_finish_unknown_while_algo_down(pg_db, venues, clock, tmp_path):
    venues.products = venues.products[:2]
    venues.unknown = ETH
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.three_minute(Event())
        assert s.tick()["pending"] and len(venues.posts) == 2
        old = venues.transport.handler

        def fail(req):
            if req.url.path.endswith("/trade/orders-algo-pending"):
                raise httpx.ReadTimeout("fixture")
            return old(req)

        venues.transport.handler = fail
        assert not s.finish(immediate=True)["verified"]
        venues.transport.handler = old
        clock[0] += 1000
        assert not s.tick()["verified"]
        view = s.tick()
        assert view["resumeExits"] and not s._active.is_set() and len(venues.posts) == 2
        s.three_minute(Event(), fast_finish=True)
        assert len(venues.posts) == 3 and venues.posts[-1][1]["instId"] == BTC
        for _ in range(3):
            clock[0] += 9000
            view = s.tick()
            assert view["finishing"] and view["finishIsolated"] == [ETH]
        assert not venues.positions and len(venues.posts) == 3


@pytest.mark.postgres
@pytest.mark.parametrize(
    "case",
    [
        "closed",
        "incomplete",
        "original",
        "duplicate",
        "split",
        "other",
        "cross_time",
        "prior",
        "conflict",
        "missing_type",
        "direction",
        "newer",
        "shortfall",
        "disagree",
        "no_last",
        "pages",
        "later",
        "wrong_time",
        "wrong_client",
    ],
)
def test_external_close_after_lost_exit(pg_db, venues, clock, tmp_path, monkeypatch, case):
    """模拟只减仓超时，原号 51603，用户独立平仓后重启。"""
    venues.products = venues.products[:1]
    # 先按原读取器核验真实包，再注入故障场景信号，避免改变校验向量。
    verified = three.load(tmp_path)
    monkeypatch.setattr(three, "load", lambda _: verified)
    monkeypatch.setattr(three, "score", lambda *_: (0.375, -45.0))
    venues.data["trade/orders-history"] = []
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.three_minute(Event())
        s.tick()
        symbol = next(iter(venues.positions))
        venues.hide.add(symbol)

        def timeout(req):
            assert json.loads(req.content)["reduceOnly"] is True
            raise httpx.ReadTimeout("fixture")

        venues.post = timeout
        clock[0] += 500
        s.finish(immediate=True)
        s.pause()
        intent = s._state["book"][symbol]["pending"]
        clock[0] += 3_900_000
        assert not s.tick().get("canRetire")
        venues.positions.clear()
        venues.protection.clear()
    posted = len(venues.posts)
    body = intent["body"]
    manual = dict(
        body,
        clOrdId="",
        instType="SWAP",
        ordId="701",
        state="filled",
        category="normal",
        reduceOnly="true",
        accFillSz=body["sz"],
        cTime=str(clock[0] - 2000),
        uTime=str(clock[0] - 1000),
    )
    trade = {
        "instId": symbol,
        "instType": "SWAP",
        "posSide": "net",
        "ordId": "701",
        "tradeId": "901",
        "billId": "801",
        "clOrdId": "",
        "subType": "6",
        "side": "buy",
        "fillSz": body["sz"],
        "fillPx": "99",
        "fee": "-0.001",
        "feeCcy": "USDT",
        "fillTime": manual["uTime"],
    }
    venues.data["trade/orders-history"] = [manual]
    venues.data["trade/fills"] = [trade]
    success = case in {"closed", "prior", "cross_time", "missing_type", "pages", "later"}
    if case not in {"closed", "no_last"}:
        manual.update(
            tradeId="901", fillTime=trade["fillTime"], fillPx="99", fillSz=trade["fillSz"]
        )
    if case in ("cross_time", "no_last"):
        trade["fillTime"] = str(int(manual["cTime"]) - 8)
        if case != "no_last":
            manual["fillTime"] = trade["fillTime"]
    if case == "later":
        manual["uTime"] = str(int(trade["fillTime"]) - 5)
    if case == "missing_type":
        trade.pop("subType")
        trade.update(execType="T", clOrdId="manualClose")
    if case == "wrong_client":
        manual["clOrdId"] = "manualClose"
        trade["clOrdId"] = "otherClose"
    if case == "wrong_time":
        manual["fillTime"] = str(int(trade["fillTime"]) - 1)
    if case == "direction":
        trade["side"] = "sell"
    if case == "shortfall":
        trade["fillSz"] = manual["fillSz"] = "0.1"
    if case == "conflict":
        trade["subType"] = "5"
    if case in ("prior", "newer", "pages", "disagree"):

        def query(req):
            q = req.url.params
            assert q["instId"] == symbol
            if "ordId" in q:
                assert q["ordId"] == "701"
                return response([trade if case != "disagree" else dict(trade, fee="-0.012")])
            if "after" in q:
                assert q["after"] == "1001"
                return response([trade])
            old = dict(
                trade,
                ordId="790",
                fillTime=str(intent["created"] + (1 if case == "newer" else -25)),
                ts=str(intent["created"] + 3),
            )
            if case == "pages":
                return response(
                    [dict(old, billId=str(i), tradeId=str(i)) for i in range(1100, 1000, -1)]
                )
            return response([dict(old, billId="777", tradeId="773"), trade])

        venues.data["trade/fills"] = query
    if case == "incomplete":
        venues.data["trade/fills"] = []
    if case == "duplicate":
        venues.data["trade/orders-history"].append(dict(manual, ordId="702"))
    if case == "split":
        success = True
        half = str(D(body["sz"]) / 2)
        manual.update(sz=half, accFillSz=half, fillSz=half)
        trade.update(fillSz=half)
        venues.data["trade/orders-history"].append(dict(manual, ordId="702", tradeId="902"))
        other = dict(trade, ordId="702", tradeId="902", billId="802")

        def split(req):
            oid = req.url.params.get("ordId")
            return response([t for t in (other, trade) if not oid or t["ordId"] == oid])

        venues.data["trade/fills"] = split
    if case == "other":
        trade["subType"] = "3"
    if case == "original":
        trade["clOrdId"] = manual["clOrdId"] = body["clOrdId"]
        venues.hide.clear()
        venues.orders[body["clOrdId"]] = manual
        venues.data["trade/order"] = [manual]
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        view = s.connect()
        if case == "original":
            assert view["state"] == "ended" and not view.get("canRetire")
        else:
            assert view["canRetire"]
            with pytest.raises(Rejected):
                s.retire()
            result = s.retire(confirmed=True)
            assert (result["state"] == "ended") == success
            assert not any(
                e["kind"] == "fill" and e.get("ordId") == "701" for e in records(pg_db[0])
            )
            if success:
                assert s._state["externalClose"]["original"] == body["clOrdId"]
                with pytest.raises(Rejected):
                    s.retire(confirmed=True)
            else:
                assert result["retireIssue"] and result["pending"]
                expected = {
                    "conflict": "方向矛盾",
                    "shortfall": "少于",
                    "direction": "买卖方向",
                    "other": "开仓",
                    "newer": "其他委托号",
                    "wrong_time": "末笔成交时刻",
                    "no_last": "早于委托创建",
                    "duplicate": "其他历史委托",
                    "wrong_client": "客户编号冲突",
                    "disagree": "查询的逐笔",
                    "incomplete": "未查到该平仓",
                }
                assert expected[case] in result["retireIssue"]
                assert "701" not in result["retireIssue"]
    assert len(venues.posts) == posted


@pytest.mark.parametrize(
    "side,subtype", [("buy", "6"), ("sell", "5"), ("buy", None), ("sell", "2")]
)
def test_manual_net_close_report_32_contracts(side, subtype):
    from autosali.demo_external_close import Incomplete, verify_trades

    t = 1_800_000_000_000
    record = {
        "instId": "CRV-USDT-SWAP",
        "posSide": "net",
        "side": side,
        "ordId": "730",
        "cTime": str(t + 1),
        "uTime": str(t + 3),
        "tradeId": "82",
        "fillTime": str(t + 2),
        "fillSz": "12",
        "fillPx": "0.33",
    }
    a = {
        "tradeId": "81",
        "ordId": "730",
        "execType": "T",
        "subType": subtype,
        "fillTime": str(t),
        "side": side,
        "fillSz": "20",
        "fillPx": "0.33",
    }
    b = dict(a, tradeId="82", fillTime=str(t + 2), fillSz="12")
    verify_trades(record, [a, b], side, t - 3_840_000, t + 1000, D(32))
    with pytest.raises(Incomplete, match="早于委托创建"):
        verify_trades(
            record, [dict(a, fillTime=str(t - 2000)), b], side, t - 3_840_000, t + 1000, D(32)
        )
    with pytest.raises(Incomplete, match="末笔成交编号"):
        verify_trades(record, [a], side, t - 3_840_000, t + 1000, D(32))


@pytest.mark.postgres
@pytest.mark.parametrize(
    "case",
    [
        "healthy",
        "cancel",
        "lost",
        "changed",
        "stale",
        "swapped",
        "slow",
        "identity",
        "stop",
        "repeated",
        "unknown",
        "conflict",
    ],
)
def test_algo_sample_same_run(pg_db, venues, clock, tmp_path, case):
    venues.products = venues.products[:3]
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        live = s.three_minute(Event(), rolling=True, cost_aware=True, dynamic=True)
        for _ in range(3):
            s.tick()
        assert len(venues.posts) == len(venues.positions) == len(venues.protection) == 3
        api = s._binding.api
        stop = venues.protection[BTC]
        if case == "unknown":
            api._unknown = True
        field = "algoClOrdId" if case == "conflict" else "uTime"
        saved = stop.get(field)
        stop[field] = "sensitive-fixture"
        v = s.tick()
        assert v["state"] == "blocked" and not v["verified"] and not api._running
        assert v["fault"]["faultCheck"] == "algo_" + field.lower()
        assert v["fault"]["faultEndpoint"] == "ALGOS" and v["fault"]["faultHTTP"] == 200
        assert "sensitive-fixture" not in str(v) + str(records(pg_db[0]))
        if case in ("unknown", "conflict"):
            assert not v.get("canRecover")
            return
        assert v["canRecover"] and api._write_hold and not v.get("resumeExits")
        if case == "repeated":
            assert s.tick()["canRecover"] and not api._running
        if saved is None:
            del stop[field]
        else:
            stop[field] = saved
        assert s.tick()["canRecover"] and not api._running
        with pytest.raises(Rejected):
            s.recover()
        first = s.recover(confirmed=True)
        assert first["recoveryChecks"] == 1 and api._write_hold and len(venues.posts) == 3
        if case == "cancel":
            s.pause()
        if case == "lost":
            venues.protection.pop(BTC)
        if case == "slow":
            normal_lookup = s._lookup

            def slow_lookup(pending):
                clock[0] += 2100
                return normal_lookup(pending)

            s._lookup = slow_lookup
        if case == "swapped":
            stop["algoId"] = "1234567890"
        if case == "identity":
            venues.data["account/config"] = [{}]
        if case == "changed":
            next(iter(venues.executions.values()))["fee"] = "-0.002"
        if case == "stale":
            clock[0] += three.STEP
        if case == "stop":
            venues.positions[BTC]["markPx"] = "50" if D(venues.positions[BTC]["pos"]) > 0 else "150"
        result = s.tick()
        if case == "slow":
            assert result["fault"]["faultCheck"] == "recheck_timeout"
        assert result["sessionId"] == live["sessionId"] and len(venues.posts) == 3
        if case in ("healthy", "repeated"):
            assert result["state"] == "running" and result["portfolio"]["verified"]
            assert result["fault"]["faultRecovered"] and api._running and not api._write_hold
            assert result["reviewSha256"] == strategy.DYNAMIC_REVIEW
            assert len([r for r in records(pg_db[0]) if r["kind"] == "fill"]) == 3
        else:
            assert result["state"] in ("paused", "blocked") and not api._running
            assert not result.get("canRecover")


@pytest.mark.postgres
@pytest.mark.parametrize("five", ["exits"])
@pytest.mark.parametrize("skip_third", [False, True])
async def test_finder_algo_sample_explore(
    pg_db, venues, monkeypatch, tmp_path, keychain, multi_catalog, five, skip_third
):
    from autosali.okx import features

    monkeypatch.setattr(
        demo.DemoController, "_official", staticmethod(lambda v: v["source"] == "fixture")
    )
    monkeypatch.setattr(demo, "PERIOD", 0.05)
    monkeypatch.setattr(features, "INTERVAL", 0)
    venues.products = venues.products[:4] if skip_third else venues.products[:3]
    leverage_reads = 0
    handler = venues.transport.handler

    def public(req):
        nonlocal leverage_reads
        if req.headers.get("x-simulated-trading") == "1":
            if (
                skip_third
                and req.url.path.endswith("/account/leverage-info")
                and req.url.params["instId"] == SOL
            ):
                leverage_reads += 1
                if leverage_reads == 2:
                    return response(
                        [{"instId": SOL, "mgnMode": "isolated", "posSide": "net", "lever": "3"}]
                    )
            return handler(req)
        assert req.method == "GET" and not any(k.startswith("ok-access") for k in req.headers)
        if req.url.path.endswith("/public/instruments"):
            return response(venues.products)
        assert req.url.path.endswith("/market/history-candles")
        return response(
            previous.minutes(
                int(req.url.params["after"]),
                previous="99.5" if req.url.params["instId"] == ETH else "102",
            )
        )

    venues.transport.handler = public
    identity = multi_catalog(2, 5)
    async with socket(pg_db, tmp_path, monkeypatch) as request:

        async def wait_for(predicate):
            async with asyncio.timeout(12):
                while True:
                    view = (await request(op="snapshot"))["data"]["demo"]
                    if predicate(view):
                        return view
                    await asyncio.sleep(0.025)

        assert (await request(**CONFIG, revision=(await settled(request))["revision"]))["ok"]
        cmd = dict(
            op="demoThree",
            confirmed=True,
            model=three.MODEL,
            revision=(await settled(request))["revision"],
            contract=strategy.EXITS,
            fullBudget=True,
            sizingSha256=strategy.CASH,
            reviewSha256=strategy.DYNAMIC_REVIEW,
            featureSha256=three.PUBLIC,
            **identity,
        )
        assert (await request(**cmd))["ok"]
        live = await wait_for(
            lambda v: (
                v["state"] == "running" and not v["pending"] and len(v["account"]["positions"]) == 3
            )
        )
        assert live["strategy"]["rule"]["id"] == "explore" and live["strategy"]["limit"] == 5
        detail = {r["instId"]: r for r in live["scanRows"]}
        assert set(detail) == {r["instId"] for r in venues.products}
        assert not live["scanWaiting"] and not live["scanQueued"]
        assert all(
            not {"decisionId", "features", "clOrdId", "ordId"} & r.keys() for r in detail.values()
        )
        if skip_third:
            assert detail[SOL]["entryCheck"] == "entry_spec"
            assert live["verified"] and not live["reviewRequired"] and leverage_reads == 2
            assert set(venues.positions) == {BTC, ETH, "XRP-USDT-SWAP"}
            assert len(venues.posts) == len(venues.protection) == 3
            assert any(
                e.get("entryCheck") == "entry_spec" and e["kind"] == "order"
                for e in records(pg_db[0])
            )
            return
        venues.protection[BTC]["uTime"] = "bad-sample"
        blocked = await wait_for(lambda v: v.get("canRecover"))
        assert blocked["fault"]["faultCheck"] == "algo_utime"
        assert not (await request(op="demoVerify", revision=blocked["revision"]))["ok"]
        del venues.protection[BTC]["uTime"]
        confirm = {"op": "demoRecover", "confirmed": True, "revision": blocked["revision"]}
        assert (await request(**confirm))["ok"]
        assert not (await request(**confirm))["ok"]
        recovered = await wait_for(lambda v: v["state"] == "running" and v["verified"])
        assert recovered["portfolio"]["verified"] and recovered["fault"]["faultRecovered"]
        assert all(
            recovered[key] == live[key]
            for key in (
                "strategy",
                "sessionId",
                "startedAt",
                "featureSha256",
                "reviewSha256",
                "sizingSha256",
                "fullBudget",
            )
        )
        assert len(venues.posts) == len(venues.protection) == 3


@pytest.mark.postgres
def test_readonly_two_protections_after_restart(pg_db, venues, clock, tmp_path):
    """收尾重启后只有验证连接，先隔离缺失子单，再由原单证明逐币结案。"""
    venues.products = venues.products[:2]
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as sess:
        sess.connect()
        old = sess.three_minute(Event())
        sess.tick()
        sess.tick()
        assert sess.finish()["finishStep"] == "position"
    assert len(venues.posts) == len(venues.protection) == 2
    clock[0] += three.STEP
    stamp = str(clock[0])
    stops, orders, fills = {}, {}, {}
    for n, stop in enumerate(venues.protection.values(), 801):
        oid = str(n)
        symbol = stop["instId"]
        stops[stop["algoClOrdId"]] = dict(
            stop,
            state="effective",
            actualSide="sl",
            actualSz=stop["sz"],
            triggerTime=stamp,
            ordIdList=[oid],
            ordId=oid,
            failCode="0",
        )
        orders[oid] = {
            "instType": "SWAP",
            "instId": symbol,
            "tdMode": "isolated",
            "posSide": "net",
            "side": stop["side"],
            "state": "filled",
            "ordType": "market",
            "reduceOnly": "true",
            "ordId": oid,
            "algoId": stop["algoId"],
            "sz": stop["sz"],
            "accFillSz": stop["sz"],
            "uTime": stamp,
        }
        fills[oid] = [
            {
                "instType": "SWAP",
                "instId": symbol,
                "side": stop["side"],
                "posSide": "net",
                "ordId": oid,
                "tradeId": oid,
                "billId": oid,
                "fillTime": stamp,
                "fillPx": "100",
                "feeCcy": "USDT",
                "fee": "-0.001",
                "fillSz": stop["sz"],
            }
        ]
    venues.protection.clear()
    venues.positions.clear()
    hidden = {"802"}
    venues.data["trade/order-algo"] = lambda r: response([stops[r.url.params["algoClOrdId"]]])
    venues.data["trade/order"] = lambda r: response(
        [] if r.url.params["ordId"] in hidden else [orders[r.url.params["ordId"]]]
    )
    venues.data["trade/fills"] = lambda r: response(fills.get(r.url.params.get("ordId"), []))
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as sess:
        view = sess.connect()
        assert view["finishing"] and view["sessionId"] == old["sessionId"]
        assert view["fault"]["faultCheck"] == "history_order_missing"
        assert not sess._binding.api._running and len(view["finishRemaining"]) == 1
        hidden.clear()
        view = sess.tick()
        assert view["state"] == "ended" and not view["pending"] and not view["hasPosition"]
        assert len(venues.posts) == 2
        exits = [r for r in records(pg_db[0]) if r["kind"] == "fill" and r["ordId"] in orders]
        assert sorted(r["ordId"] for r in exits) == ["801", "802"]


@pytest.mark.postgres
@pytest.mark.parametrize("five", ["exits"])
@pytest.mark.parametrize(
    "case,check",
    [
        ("budget", "entry_seat_gross"),
        ("late", "entry_expired"),
        ("market", "entry_market_read"),
        ("account", "entry_account_read"),
        ("config", "entry_unverified"),
        ("mode", "entry_leverage"),
        ("protection", "held_protection_count"),
        ("size", "held_position_size"),
        ("stop", "held_strategy_stop"),
        ("unknown", None),
        ("pause", "entry_paused"),
    ],
)
def test_three_preflight_scope(
    pg_db, venues, clock, tmp_path, multi_catalog, monkeypatch, five, case, check
):
    """两仓有保护、第二笔逐笔未齐。第三笔只改动模拟 HTTP 读取，不注入账户结论。"""
    from autosali.control import demo_observe, demo_research, trade_timeline

    venues.products = venues.products[:4]
    monkeypatch.setattr(three, "score", lambda *_: (0.4, -0.2))
    previous_send = venues.transport.handler
    previous_check = DemoAPI._check_entry
    delayed = True
    probing = False
    if case == "unknown":
        venues.unknown = SOL

    def precheck(api, body, **kw):
        nonlocal probing
        probing = body["instId"] == SOL
        try:
            return previous_check(api, body, **kw)
        finally:
            probing = False

    def send(req):
        path = req.url.path
        if path.endswith("/trade/fills") and delayed and req.url.params.get("instId") == ETH:
            return response([])
        if path.endswith("/market/books"):
            return response(
                [
                    {
                        "asks": [["100.01", "5000", "0", "1"]],
                        "bids": [["99.99", "5000", "0", "1"]],
                        "ts": str(clock[0]),
                    }
                ]
            )
        if path.endswith("/account/balance"):
            # 3 倍杠杆、满预算、5 席。仅 1 bp 权益下移就使原本恰好达标的 998 张失效。
            equity = "4999.50" if probing and case == "budget" else "5000"
            return response(
                [{"details": [dict(DETAIL, eq=equity, availBal="4000", uTime=str(clock[0]))]}]
            )
        if path.endswith("/account/leverage-info"):
            if probing and case == "market":
                raise httpx.ReadTimeout("sensitive-fixture")
            return response(
                [
                    {
                        "instId": req.url.params["instId"],
                        "mgnMode": "isolated",
                        "posSide": "long" if probing and case == "mode" else "net",
                        "lever": "3",
                    }
                ]
            )
        if probing and path.endswith("/account/config") and case == "config":
            return response([], code="50113")
        if probing and path.endswith("/account/positions"):
            if case == "size":
                return response([dict(v, pos="-1") for v in venues.positions.values()])
            if case == "stop":
                venues.positions[BTC]["markPx"] = "100.65"
            if case == "account":
                raise httpx.ReadTimeout("sensitive-fixture")
        if probing and path.endswith("/trade/orders-algo-pending"):
            if case == "late" and req.url.params["ordType"] == "conditional,oco":
                clock[0] += 5001
            if case == "protection":
                return response([])
            if case == "pause":
                s.request_pause()
        return previous_send(req)

    monkeypatch.setattr(DemoAPI, "_check_entry", precheck)
    venues.transport.handler = send
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        v = s.three_minute(
            Event(),
            identity=multi_catalog(2, 5),
            target_percent=strategy.FULL,
            rolling=True,
            cost_aware=True,
            dynamic=True,
        )
        sid = v["sessionId"]
        clock[0] += 1000
        v = s.tick()
        assert [b["instId"] for _, b in venues.posts] == [BTC, ETH], v.get("fault")
        original_positions = venues.protection.copy()
        clock[0] += 1000
        v = s.tick()
        delayed = False
        events = records(pg_db[0])
        assert "sensitive-fixture" not in str(events)
        rows = [x for x in events if x.get("instId") == SOL and x["kind"] == "order"]
        if case == "unknown":
            assert [x["state"] for x in rows] == ["intent", "unknown"]
            for _ in range(3):
                v = s.tick()
                assert v["pending"] and v["reviewRequired"] and s._binding.api._unknown
            assert len(venues.posts) == 3
            return
        assert [x["state"] for x in rows] == ["intent", "rejected"], (
            v.get("fault"),
            [x["state"] for x in rows],
        )
        refusal = rows[-1]
        assert (
            refusal["entryCheck"] == check and not refusal["submittedAt"] and not refusal["ordId"]
        )
        assert (
            SOL not in s._state["book"]
            and len(venues.posts) == 2
            and original_positions == venues.protection
        )
        entry = demo_research.record(None, 1, clock[0], refusal, clock[0])[0]
        assert entry["entryCheck"] == check and "未发送" in entry["reason"]
        from autosali.provmo3m import bridge

        assert bridge.select(refusal)["entryCheck"] == check
        for invalid in ({"entryCheck": "secret"}, {"submittedAt": clock[0]}, {"ordId": "1"}):
            assert "entryCheck" not in bridge.select(refusal | invalid)
        timeline = trade_timeline.describe(
            demo_observe._event(1, clock[0], refusal), refusal, demo_observe.display_time
        )
        assert "未发送" in timeline["title"] and "回执时间" not in str(timeline)
        if case in ("protection", "size", "config", "mode"):
            assert v["state"] == "blocked" and not v["verified"] and not v["fault"]["faultPending"]
            if case != "config":
                assert v["fault"]["faultEndpoint"] == "LOCAL" and v["fault"]["faultCheck"] == check
            for _ in range(3):
                assert s.tick()["state"] == "blocked" and len(venues.posts) == 2
            return
        assert not v["reviewRequired"] and v["pending"]
        if case == "pause":
            s.pause()
            assert s.tick()["state"] == "paused" and len(venues.posts) == 2
            return
        if case == "account":
            assert v["recoveryChecks"] == 0 and s._binding.api._write_hold
            assert s.tick()["recoveryChecks"] == 1 and len(venues.posts) == 2
            v = s.tick()
            assert v["state"] == "running" and v["verified"] and not v["pending"]
            assert v["fault"]["faultRecovered"] and len(venues.posts) == 2
            return
        assert s._scan.entered == 2 and v["threeScan"]["scanRefused"] == 1
        assert v["state"] == "running" and v["verified"] and v["sessionId"] == sid
        assert v["portfolio"]["checkingReceipt"]
        v = s.tick()
        if case == "stop":
            assert len(venues.posts) == 3 and venues.posts[-1][1]["reduceOnly"]
            assert venues.posts[-1][1]["instId"] == BTC
            return
        assert [o["instId"] for _, o in venues.posts] == [BTC, ETH, "XRP-USDT-SWAP"]
        assert all(venues.protection[k] == p for k, p in original_positions.items())
        v = s.tick()
        assert v["verified"] and not v["pending"] and not v["reviewRequired"]
        assert len(venues.posts) == 3 and len(v["fills"]) == 3
        venues.products = venues.products[:2] + venues.products[3:]
        for i in range(2):
            clock[0] += three.STEP
            v = s.tick()
            assert all(x["extensions"] == i + 1 for x in v["portfolio"]["items"])
            assert len(venues.posts) == 3 and v["state"] == "running"


@pytest.mark.postgres
@pytest.mark.parametrize(
    "case", ["fresh", "expired", "pause", "finish", "conflict", "recheck_block", "long"]
)
def test_inflight_scan_survives_only_verified_short_reads(pg_db, venues, clock, tmp_path, case):
    """首笔被受理后遇到账户只读超时。复核不发单，也不重复打分或补发首笔。"""
    venues.products = venues.products[:2]
    clock[0] = clock[0] // three.BAR * three.BAR + 1000
    send = venues.transport.handler

    def fail(req):
        if req.url.path.endswith("/account/positions"):
            raise httpx.ReadTimeout("fixture")
        return send(req)

    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        start = s.three_minute(Event())
        assert len(venues.posts) == 1 and len(start["scanWaiting"]) == 1
        symbol = start["scanWaiting"][0]
        first = venues.posts[0][1]
        assert symbol != first["instId"]
        venues.transport.handler = fail
        retry = s.tick()
        assert retry["recoveryChecks"] == 0 and retry["scanWaiting"] == [symbol]
        venues.transport.handler = send
        clock[0] += 91000 if case == "long" else 61000 if case == "expired" else 1000
        if case == "pause":
            assert not s.pause()["scanWaiting"]
            s.tick()
            assert len(venues.posts) == 1
            return
        if case == "long":
            view = s.tick()
            assert not view["scanWaiting"] and view["canRecover"]
            assert len(venues.posts) == 1
            return
        once = s.finish(immediate=True) if case == "finish" else s.tick()
        assert once["recoveryChecks"] == 1 and len(venues.posts) == 1
        if case == "conflict":
            venues.protection.clear()
        twice = s.tick()
        if case == "finish":
            assert not twice["scanWaiting"]
            for _ in range(3):
                if twice["state"] == "ended":
                    break
                twice = s.tick()
            assert twice["state"] == "ended" and len(venues.posts) == 2
            assert (
                venues.posts[-1][1]["reduceOnly"]
                and venues.posts[-1][1]["instId"] == first["instId"]
            )
            return
        if case == "conflict":
            assert not s._active.is_set() and not twice["verified"] and len(venues.posts) == 1
            return
        assert twice["verified"] and twice["state"] == "running" and len(venues.posts) == 1
        if case == "recheck_block":
            venues.protection.clear()
        new = s.tick()
        if case == "fresh":
            assert len(venues.posts) == 2 and venues.posts[-1][1]["instId"] == symbol
            assert venues.posts[-1][1]["clOrdId"] != first["clOrdId"]
            settled_view = s.tick()
            assert not settled_view["pending"] and len(venues.posts) == 2
            assert settled_view["threeScan"]["scanPredicted"] == 2
        elif case == "expired":
            assert not new["scanWaiting"] and len(venues.posts) == 1
            assert "入场时间窗已过" in next(
                r["reason"] for r in new["scanRows"] if r["instId"] == symbol
            )
        else:
            assert not any(r["instId"] == symbol for _, r in venues.posts)
