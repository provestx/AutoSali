"""三分钟独立探索。只使用模拟适配器的内存传输，禁止实际网络。"""

import json
from contextlib import closing
from decimal import Decimal as D
from functools import partial
from threading import Event

import httpx
import pytest
import test_demo_experiment as daily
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

    def send(req):
        if req.url.path.endswith("/history-candles"):
            assert req.headers.get_list("x-simulated-trading") == ["1"]
            assert req.method == "GET" and req.url.host == "openapi.okx.com"
            assert not any(k.startswith("ok-access") for k in req.headers)
            q = req.url.params
            t = clock[0] // 60000 * 60000
            assert (
                q["instId"] in three.SYMBOLS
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
        monkeypatch.setattr(three, "now_ms", lambda: clock[0] + 60000)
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
