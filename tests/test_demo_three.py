"""三分钟独立探索。只使用模拟适配器的内存传输，禁止实际网络。"""

import json
from contextlib import closing
from decimal import Decimal as D
from functools import partial
from threading import Event

import httpx
import pytest
import test_demo_experiment as daily
from test_account import swap
from test_demo_api import KEYS, DemoAPI, response
from test_demo_control import CONFIG, redacted, settled, socket
from test_demo_session import records

from autosali import demo_session as runtime
from autosali import demo_three as three
from autosali import demo_three_strategy as rule
from autosali.control import demo, demo_observe
from autosali.okx import demo as adapter
from autosali.settings import Rejected

exchange, keychain, clock = daily.exchange, daily.keychain, daily.clock


def minutes(t, previous="102", last="100"):
    return [
        [str(t - (i + 1) * three.BAR), x, x, x, x, "1", "1", x, "1"]
        for i in range(31)
        if (x := last if i == 0 else previous)
    ]


@pytest.fixture
def market(clock, exchange, monkeypatch):
    clock[0] = 1798441200000 + 16300
    monkeypatch.setattr(three, "now_ms", lambda: clock[0])
    monkeypatch.setattr(demo_observe, "now_ms", lambda: clock[0])
    old = exchange.transport.handler
    calls = []

    universe = [swap(k, instFamily=k + "-USDT", groupId="4") for k in ("BTC", "ETH")]
    exchange.products = universe
    exchange.quotes = {}
    exchange.excluded = set()

    def send(req):
        assert req.headers.get_list("x-simulated-trading") == ["1"]
        if req.url.path.endswith("/instruments") and "instId" not in req.url.params:
            assert req.url.params["instType"] == "SWAP"
            assert ("ok-access-key" in req.headers) == ("/account/" in req.url.path)
            return response(
                [
                    r
                    for r in exchange.products
                    if "/public/" in req.url.path or r["instId"] not in exchange.excluded
                ]
            )
        if req.url.path.endswith("/tickers"):
            assert "ok-access-key" not in req.headers
            return response(
                [
                    {
                        "instId": r["instId"],
                        "instType": "SWAP",
                        "volCcy24h": "1000",
                        "askSz": "30",
                        "bidSz": "30",
                        "askPx": "100.01",
                        "bidPx": "99.99",
                        "ts": str(clock[0]),
                    }
                    | exchange.quotes.get(r["instId"], {})
                    for r in exchange.products
                ]
            )
        if req.url.path.endswith("/history-candles"):
            assert req.headers.get_list("x-simulated-trading") == ["1"]
            assert req.method == "GET" and req.url.host == "openapi.okx.com"
            assert not any(k.startswith("ok-access") for k in req.headers)
            q = req.url.params
            t = clock[0] // 60000 * 60000
            assert (
                q["instId"] in [r["instId"] for r in exchange.products]
                and q["bar"] == "1m"
                and q["limit"] == "31"
                and q["after"] == str(t)
            )
            calls.append(q["instId"])
            return response(minutes(t))
        return old(req)

    exchange.transport = httpx.MockTransport(send)
    exchange.post = lambda req: daily.fill(exchange, clock, json.loads(req.content))
    monkeypatch.setattr(adapter, "DemoAPI", partial(DemoAPI, transport=exchange.transport))
    return calls


@pytest.fixture
def signals(market, monkeypatch):
    monkeypatch.setattr(three, "load", lambda home: {})
    monkeypatch.setattr(three, "score", lambda *a: (0.61, 0.7))
    return market


def test_pack_and_minutes(tmp_path):
    (tmp_path / three.FILE).write_bytes(b"wrong")
    with pytest.raises(Rejected):
        three.load(tmp_path)
    t = 1798441200000
    rows = minutes(t)
    assert three.window(rows, t)[1] == ["1"] * 31
    for i, value in ((8, "0"), (0, str(t)), (0, rows[1][0]), (5, "0"), (4, "nan")):
        bad = minutes(t)
        bad[0][i] = value
        with pytest.raises(Rejected):
            three.window(bad, t)
    assert rule.direction(D(".55"), 1) == "long"
    assert rule.direction(D(".45"), -1) == "short"
    assert rule.direction(D(".45"), -10, comparison=True) == "flat"
    assert rule.direction(D(".45"), -11, comparison=True) == "short"
    assert rule.direction(D(".55"), -1) == "flat"


@pytest.mark.postgres
def test_three_entry_protection_and_expiry(pg_db, clock, exchange, signals):
    conn = pg_db[0]
    with closing(runtime.DemoSession(conn, KEYS)) as session:
        assert session.connect()["canThree"]
        live = session.three_minute(Event())
        assert live["state"] == "running" and live["pending"]
        assert signals == list(three.SYMBOLS)
        assert len(exchange.posts) == 1
        assert session.tick()["protection"]["verified"]
        assert session.tick()["hasPosition"] and len(exchange.posts) == 1
        assert session.finish()["state"] == "finishing" and len(exchange.posts) == 1
        clock[0] = live["threePoints"][0]["targetEnd"] + 200
        assert session.tick()["pending"] and len(exchange.posts) == 2
        assert exchange.posts[-1][1]["reduceOnly"]
        assert session.tick()["state"] == "ended"
        assert len([e for e in records(conn) if e["kind"] == "fill"]) == 2


@pytest.mark.postgres
def test_three_restart_pause_labels(pg_db, clock, signals, exchange, monkeypatch):
    conn = pg_db[0]
    monkeypatch.setattr(three, "score", lambda *a: (0.51, -0.1))
    with closing(runtime.DemoSession(conn, KEYS)) as s:
        s.connect()
        run = s.three_minute(Event())
        assert run["threePoints"][0]["side"] == "flat"
        s.pause()
        clock[0] += 2000
        s.tick()
        assert len(signals) == 2
    with closing(runtime.DemoSession(conn, KEYS)) as s:
        v = s.connect()
        assert v["sessionId"] == run["sessionId"] and v["canThree"] and not v["canExperiment"]
        assert s.three_minute(Event())["threePoints"][0]["reused"]
        clock[0] += 179999
        s.tick()
        assert len(signals) == 2
        clock[0] += 1
        s.tick()
        assert len(signals) == 4 and not exchange.posts
        assert (
            len([e for e in records(conn) if e.get("predictionKind") == "three_minute_label"]) == 2
        )
        assert s.finish()["state"] == "ended"


@pytest.mark.postgres
async def test_finder_three(pg_db, tmp_path, monkeypatch, clock, signals, exchange, keychain):
    monkeypatch.setattr(
        demo.DemoController, "_official", staticmethod(lambda v: v["source"] == "fixture")
    )
    async with socket(pg_db, tmp_path, monkeypatch) as request:
        assert (await request(**CONFIG, revision=(await settled(request))["revision"]))["ok"]
        ready = await settled(request)
        command = {
            "op": "demoThree",
            "model": three.MODEL,
            "confirmed": True,
            "revision": ready["revision"],
        }
        assert not (await request(**command, contract="wrong"))["ok"]
        assert not (await request(**command, contract=rule.OLD_CONTRACT))["ok"]
        assert (await request(**command, contract=rule.CONTRACT))["ok"]
        live = await settled(request)
        assert live["pending"] and len(exchange.posts) == 1
        assert not (await request(**command, contract=rule.CONTRACT))["ok"]
        page = await request(op="demoObserve", sessionId=live["sessionId"], export={})
        events = [json.loads(line) for line in page["observation"]["export"]["lines"]]
        pred = next(
            e
            for e in events
            if e.get("predictionKind") == "three_minute" and e["instId"] == three.SYMBOLS[0]
        )
        assert (
            not pred["independent"] and not pred["a13Eligible"] and pred["labelStatus"] == "pending"
        )
        assert pred["side"] == "long" and pred["comparisonSide"] == "flat"
        assert len(pred["inputCloses"]) == len(pred["inputVolumes"]) == 31
        assert any(e["kind"] == "order" and e["decisionId"] == pred["decisionId"] for e in events)
        redacted(events)
        assert (await request(op="demoPause"))["ok"]
        assert (await settled(request))["state"] == "paused"


@pytest.mark.postgres
async def test_frozen_pack_through_finder(
    pg_db, tmp_path, monkeypatch, market, clock, exchange, keychain
):
    """可选私有向量联测。只读固定本地 ZIP，所有行情与回执均为虚拟夹具。"""
    import asyncio
    import os
    from pathlib import Path

    monkeypatch.setattr(demo, "PERIOD", 0.25)

    package = os.environ.get("TEST_PROVMO_THREE_ZIP")
    if not package:
        pytest.skip("需在隔离环境提供冻结私有纯数据包")
    (tmp_path / three.FILE).write_bytes(Path(package).read_bytes())
    three.load(tmp_path)
    monkeypatch.setattr(
        demo.DemoController, "_official", staticmethod(lambda v: v["source"] == "fixture")
    )
    async with socket(pg_db, tmp_path, monkeypatch) as request:
        assert (await request(**CONFIG, revision=(await settled(request))["revision"]))["ok"]
        ready = await settled(request)
        assert (
            await request(
                op="demoThree",
                model=three.MODEL,
                confirmed=True,
                contract=rule.CONTRACT,
                revision=ready["revision"],
            )
        )["ok"]
        live = await settled(request)
        assert live["pending"] and len(exchange.posts) == 1
        assert exchange.posts[0][1]["instId"] == three.SYMBOLS[0]
        assert exchange.posts[0][1]["side"] == "buy" and not exchange.posts[0][1]["reduceOnly"]
        assert live["threePoints"][0]["side"] == "long"

        async def wait_for(predicate):
            async with asyncio.timeout(5):
                while True:
                    view = await settled(request)
                    if predicate(view):
                        return view
                    await asyncio.sleep(0.05)

        await wait_for(lambda v: v.get("hasPosition") and v["protection"]["verified"])
        clock[0] += three.STEP
        flat = await wait_for(
            lambda v: len(v.get("fills", [])) == 2 and not v["pending"] and not v["hasPosition"]
        )
        assert len(exchange.posts) == 2 and exchange.posts[-1][1]["reduceOnly"]
        assert (await request(op="demoEnd", confirmed=True, revision=flat["revision"]))["ok"]
        assert (await settled(request))["state"] == "ended"
        page = await request(op="demoObserve", sessionId=live["sessionId"], export={})
        events = [json.loads(line) for line in page["observation"]["export"]["lines"]]
        forecasts = [e for e in events if e.get("predictionKind") == "three_minute"]
        assert len(forecasts) == 4
        assert all(e["modelDomain"] == "original" and e["shadowFlatBps"] == "0" for e in forecasts)
        for row in forecasts:
            if row["labelStatus"] == "mature":
                assert D(row["marketReturnBps"]) == 0
                assert D(row["matureLongBps"]) == D(row["matureShortBps"]) == -12
                assert row["matureFlatBps"] == "0"
        assert {f["labelStatus"] for f in forecasts} == {"pending", "mature"}
        assert all(f["labelUp"] is False for f in forecasts if f["labelStatus"] == "mature")
        assert all(f["comparisonSide"] == "flat" and f["side"] == "long" for f in forecasts)
        fills = [e for e in events if e["kind"] == "fill"]
        assert len(fills) == 2 and all(e["fee"] == "-0.001" and e["slippageBps"] for e in fills)
        assert len({e["decisionId"] for e in fills}) == 1
        redacted(events)


@pytest.mark.postgres
@pytest.mark.parametrize("failure", ["timeout", "stale", "fee", "gap", "short", "clock"])
def test_three_rejection_and_no_retry(pg_db, clock, signals, exchange, monkeypatch, failure):
    if failure == "timeout":

        def timeout(r):
            raise httpx.ReadTimeout("timeout")

        exchange.post = timeout
    elif failure == "fee":
        exchange.data["account/trade-fee"][0]["feeGroup"][0]["taker"] = "-0.0009"
    elif failure == "stale":
        exchange.data["public/mark-price"] = [
            {
                "instId": "BTC-USDT-SWAP",
                "instType": "SWAP",
                "ts": str(clock[0] - 6000),
                "markPx": "100",
            }
        ]
    elif failure == "gap":
        monkeypatch.setattr(DemoAPI, "research_minutes", lambda *a: ([], clock[0]))
    elif failure == "short":
        monkeypatch.setattr(three, "score", lambda *a: (0.39, -0.5))
    else:

        def late(*_):
            clock[0] += 60000
            return 0.62, 1.5

        monkeypatch.setattr(three, "score", late)
    with closing(runtime.DemoSession(pg_db[0], KEYS)) as s:
        s.connect()
        view = s.three_minute(Event())
        if failure == "short":
            assert len(exchange.posts) == 1 and exchange.posts[0][1]["side"] == "sell"
            return
        if failure == "timeout":
            assert view["pending"] and len(exchange.posts) == 1
        else:
            assert not exchange.posts
        s.tick()
        assert len(exchange.posts) == int(failure == "timeout")


@pytest.mark.postgres
@pytest.mark.parametrize("symbol", ["SOL", "ETH"])
async def test_scan_finder_dynamic_protected_exit(
    pg_db, tmp_path, monkeypatch, clock, market, exchange, keychain, symbol
):
    import os
    from pathlib import Path

    package = os.environ.get("TEST_PROVMO_THREE_ZIP")
    if package:
        (tmp_path / three.FILE).write_bytes(Path(package).read_bytes())
    else:
        monkeypatch.setattr(three, "load", lambda home: {})
        monkeypatch.setattr(three, "score", lambda *a: (0.61, 0.7))
    instrument = swap(symbol, instFamily=symbol + "-USDT", groupId="4")
    target = instrument["instId"]
    exchange.products = [swap("BTC"), instrument, swap("XYZ", state="suspend"), swap("XRP")]
    exchange.excluded.add("XRP-USDT-SWAP")
    exchange.quotes["BTC-USDT-SWAP"] = {"ts": str(clock[0] - 6000)}
    monkeypatch.setattr(daily, "BTC", target)
    exchange.data["public/instruments"] = exchange.data["account/instruments"] = [instrument]
    exchange.data["account/leverage-info"][0]["instId"] = target
    exchange.data["public/position-tiers"][0]["instFamily"] = symbol + "-USDT"
    monkeypatch.setattr(
        demo.DemoController, "_official", staticmethod(lambda v: v["source"] == "fixture")
    )
    monkeypatch.setattr(demo, "PERIOD", 0.2)
    async with socket(pg_db, tmp_path, monkeypatch) as request:
        import asyncio

        assert (await request(**CONFIG, revision=(await settled(request))["revision"]))["ok"]
        req = {
            "op": "demoThree",
            "model": three.MODEL,
            "confirmed": True,
            "contract": rule.CONTRACT,
            "revision": (await settled(request))["revision"],
        }
        assert (await request(**req))["ok"]
        view = await settled(request)
        scan = view["threeScan"]
        assert scan["scanTotal"] == 4 and scan["scanQuoteExcluded"] == 1
        assert scan["scanEligible"] == scan["scanVisited"] == scan["scanPredicted"] == 1
        assert not scan["scanRemaining"] and scan["scanDone"] >= scan["scanAt"]
        assert len(exchange.posts) == 1 and view["pending"]
        order = exchange.posts[0][1]
        assert (
            order["instId"] == target
            and order["tdMode"] == "isolated"
            and order["ordType"] == "ioc"
        )
        assert order["sz"] == "0.1" and order["side"] == "buy" and order["attachAlgoOrds"]
        assert not (await request(**req))["ok"]
        async with asyncio.timeout(6):
            while not (live := await settled(request))["hasPosition"]:
                await asyncio.sleep(0.02)
        assert live["protection"]["verified"]
        assert (await request(op="demoEnd", revision=live["revision"], confirmed=True))["ok"]
        assert (await request(op="snapshot"))["data"]["demo"]["state"] == "finishing" and len(
            exchange.posts
        ) == 1
        clock[0] += three.STEP
        async with asyncio.timeout(6):
            while (await settled(request))["state"] != "ended":
                await asyncio.sleep(0.02)
        assert len(exchange.posts) == 2 and exchange.posts[-1][1]["instId"] == target
        assert exchange.posts[-1][1]["reduceOnly"]
        page = await request(op="demoObserve", sessionId=view["sessionId"], export={})
        events = [json.loads(line) for line in page["observation"]["export"]["lines"]]
        redacted(events)
        (pred,) = [e for e in events if e.get("predictionKind") == "three_minute"]
        assert pred["instId"] == target and pred["modelDomain"] == (
            "original" if symbol == "ETH" else "unverified_extrapolation"
        )
        assert (
            pred["labelStatus"] == "mature"
            and not pred["independent"]
            and not pred["trainingEligible"]
        )
        assert pred["matureFlatBps"] == "0" and D(pred["estimatedCostBps"]) == 12
        assert (
            len(
                [e for e in events if e["kind"] == "fill" and e["decisionId"] == pred["decisionId"]]
            )
            == 2
        )
        assert any(e.get("scanSymbols") == [target] and e["scanStatus"] == "queue" for e in events)


@pytest.mark.postgres
def test_progress_rotation_gaps_pause(pg_db, signals, clock, exchange, monkeypatch):
    monkeypatch.setattr(three, "score", lambda *a: (0.5, 0))
    exchange.products = [swap(f"ALT{i:03}") for i in range(39)]
    exchange.quotes.update(
        {"ALT030-USDT-SWAP": {"bidSz": "0.01"}, "ALT031-USDT-SWAP": {"askPx": "200"}}
    )
    with closing(runtime.DemoSession(pg_db[0], KEYS)) as s:
        s.connect()
        view = s.three_minute(Event())
        assert view["threeScan"]["scanVisited"] == 10 and view["threeScan"]["scanRemaining"] == 27
        assert not view["threeScan"]["scanDone"]
        assert len(signals) == 10 and len(view["threePoints"]) == 3
        clock[0] += 166000
        timed = s.tick()["threeScan"]
        assert timed["scanDone"] and timed["scanRemaining"] == 27
        clock[0] += 14000
        assert s.tick()["threeScan"]["scanVisited"] == 10
        assert len(set(signals)) == 20
        s.pause()
        clock[0] += three.STEP
        s.tick()
        assert len(signals) == 20 and not exchange.posts
        assert any(e.get("scanStatus") == "pending" for e in records(pg_db[0]))


@pytest.mark.postgres
def test_reject_crossed_or_private_mismatch(pg_db, signals, clock, exchange):
    exchange.excluded.add("BTC-USDT-SWAP")
    exchange.quotes["ETH-USDT-SWAP"] = {"bidPx": "105"}
    with closing(runtime.DemoSession(pg_db[0], KEYS)) as s:
        s.connect()
        run = s.three_minute(Event())
        assert run["threeScan"]["scanEligible"] == 0 and not run["threePoints"]
        assert not signals and not exchange.posts


@pytest.mark.postgres
def test_outside_domain_needs_explicit_authorization(pg_db, signals, clock, exchange):
    with pytest.raises(Rejected):
        three.assess(None, {}, "SOL-USDT-SWAP", clock[0], None, True)
    assert not signals and not exchange.posts
