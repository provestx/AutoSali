"""独立模拟通路。所有账户、回执和市场请求均使用进程内 MockTransport。"""

import asyncio
from contextlib import closing
from dataclasses import replace
from decimal import Decimal as D
from threading import Event

import pytest
import test_demo_portfolio as multi
import test_demo_three as legacy
from test_components import strategy_git
from test_demo_api import KEYS, response
from test_demo_session import records
from test_intent_abi import example
from test_strategy_library import action

from autosali import demo_fifteen as m
from autosali import demo_target_market as targets
from autosali.abi.contracts import OPEN, Capability, Grid, Portfolio
from autosali.demo_session import DemoSession
from autosali.okx import features
from autosali.settings import Rejected
from autosali.strategies.library import StrategyLibrary
from autosali.updates import deployment
from autosali.updates.targets import BTC, DYNAMIC, ETH

venues = multi.venues
keychain = multi.keychain
clock, exchange, market = legacy.clock, legacy.exchange, legacy.market
T = 1796084100000


class Frozen:
    digest = "d" * 64
    capability = Capability(
        digest, "0.2.1-r4", Grid(900, 84600000), (BTC,), (), T, T + 5 * m.STEP, "okx-demo", OPEN
    )
    policy = example(1)[1]

    def __init__(self):
        self.directions = {}
        self.info = {"runtime": DYNAMIC, "frozen": T - 300000}

    def batch(self, items, catalog):
        return {
            item["request"]["primary"]["symbol"]: self.predict(item["request"], catalog["digest"])
            for item in items
        }

    up = True

    def valid(self, t):
        return T <= t < T + 5 * m.STEP

    def predict(self, req, proof="c" * 64):
        t = req["target_start_ms"]
        sym = req.get("primary", {}).get("symbol", BTC)
        up = self.directions.get(sym, self.up)
        return {
            "build": self.capability.version,
            "native_symbol": BTC,
            "model_frozen_ms": self.info["frozen"],
            "component_approved": False,
            "signal_qualified": False,
            "catalog_sha256": proof,
            "eligible_market": True,
            "extrapolated": sym != BTC,
            "experimental": sym != BTC,
            "mode": "native" if sym == BTC else "extrapolated",
            "risk_status": "native-demo" if sym == BTC else "unvalidated-transfer",
            "peer_symbol": BTC if sym == ETH else ETH,
            "contract_value": "0.01",
            "volume_unit": "contracts",
            "valid_until_ms": self.capability.until,
            "target_start_ms": t,
            "target_end_ms": t + m.STEP,
            "horizon_seconds": 900,
            "symbol": sym,
            "decision_up": up,
            "decision_score": 0.53 if up else 0.46,
            "probability_up": 0.49,
            "input_cutoff_utc_ms": t - 60000,
            "return_bps": 0.5 if up else -0.5,
            "q05_bps": -31.0,
            "q50_bps": 0.5,
            "q95_bps": 32.0,
            "live_enabled": False,
            "decision_source": "B",
            "mean_source": "C",
            "quantile_sources": ["B"],
            "simulated_clock": False,
            "environment": "okx-demo",
            "demo_input": True,
            "execution_enabled": False,
            "scope": "okx-demo-prediction",
            "zip_sha256": self.digest,
            "orders_allowed": False,
            "inference_started_ms": t - 4500,
            "issued_at_ms": t - 4400,
            "observation_freeze_ms": t - 10000,
            "receipt_deadline_exclusive_ms": t,
        }


@pytest.fixture
def simulated(market, exchange, monkeypatch, clock, tmp_path):
    return install(exchange, monkeypatch, clock, tmp_path)


def install(exchange, monkeypatch, clock, tmp_path):
    class Inline:
        def __init__(self, *, target, args, **kwargs):
            self.fn, self.args = target, args

        def start(self):
            if clock[0] >= self.args[-1] - 60000:
                self.fn(*self.args)

        def is_alive(self):
            return False

    monkeypatch.setattr(targets, "Thread", Inline)
    for row in exchange.products:
        row.update(uly=row["instFamily"], listTime="1600000000000")
    frozen = Frozen()
    strategy_git(monkeypatch, frozen.policy)
    lib = StrategyLibrary(tmp_path)
    state = lib.execute({"op": "check"})
    state = lib.execute(action("install", state, frozen.policy))
    lib.execute(action("select", state, frozen.policy))
    monkeypatch.setattr(deployment, "load", lambda *args: frozen)
    monkeypatch.setattr(features, "INTERVAL", 0)
    old = exchange.transport.handler

    def feed(req):
        if "x-simulated-trading" in req.headers:
            assert req.headers["x-simulated-trading"] == "1"
            if req.url.path.endswith("/instruments") and "instId" in req.url.params:
                return response(
                    [row for row in exchange.products if row["instId"] == req.url.params["instId"]]
                )
            return old(req)
        assert req.method == "GET" and req.url.host == "openapi.okx.com"
        assert not any(k.startswith("ok-access") for k in req.headers)
        if req.url.path.endswith("instruments"):
            return response(exchange.products)
        assert req.url.path.endswith("history-candles")
        t = int(req.url.params["after"])
        mark = "100" if req.url.params["instId"] == BTC else "100.01"
        return response(
            [
                [str(t - (i + 1) * 60000), "100", "101", "99", mark, "1", "0.01", "1", "1"]
                for i in range(int(req.url.params["limit"]))
            ]
        )

    exchange.transport.handler = feed
    clock[0] = T - 30000
    return frozen


@pytest.mark.postgres
def test_btc_demo(pg_db, clock, exchange, simulated, tmp_path):
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        assert s.connect()["canFifteen"]
        v = s.fifteen_minute(
            Event(), simulated.digest, policy_digest=simulated.policy.digest, seats=1
        )
        assert v["state"] == "running" and not exchange.posts, v
        clock[0] = T - 4200
        v = s.tick()
        assert v["fifteenPoint"]["side"] == "long" and not exchange.posts, v
        clock[0] = T + 500
        v = s.tick()
        assert v["pending"] and len(exchange.posts) == 1, v
        assert exchange.posts[0][1]["instId"] == BTC
        assert s.tick()["protection"]["verified"]
        clock[0] = T + m.STEP - 30000
        s.tick()
        clock[0] = T + m.STEP - 4200
        s.tick()
        clock[0] = T + m.STEP + 500
        v = s.tick()
        assert len(exchange.posts) == 1 and v["portfolio"]["items"][0]["extensions"] == 1, v
        assert v["fifteenLabel"]["targetEnd"] == T + m.STEP
        simulated.up = False
        clock[0] = T + 2 * m.STEP - 30000
        s.tick()
        clock[0] = T + 2 * m.STEP - 4200
        s.tick()
        clock[0] = T + 2 * m.STEP + 500
        v = s.tick()
        assert len(exchange.posts) == 2 and exchange.posts[-1][1]["reduceOnly"], v
        assert not s.tick()["hasPosition"] and len(exchange.posts) == 2
        assert len([r for r in records(pg_db[0]) if r["kind"] == "fill"]) == 2
        from autosali.control.demo_observe import observe

        timeline = observe(
            pg_db[0], {"op": "demoObserve", "timeline": True}, clock=lambda: clock[0] + 10000
        )
        assert any("15 分钟" in event["title"] for event in timeline["events"])


@pytest.mark.parametrize(
    "bad",
    [
        {"scope": "public-preview-only"},
        {"symbol": ETH},
        {"demo_input": False},
        {"simulated_clock": True},
        {"live_enabled": True},
        {"horizon_seconds": 180},
        {"zip_sha256": "a" * 64},
        {"issued_at_ms": T},
        {"orders_allowed": True},
        {"observation_freeze_ms": T - 9000},
    ],
)
def test_wrong_contract(bad):
    f = Frozen()
    data = f.predict({"target_start_ms": T}) | bad
    f.predict = lambda req: data
    with pytest.raises(Rejected):
        m.forecast(f, item(), data, "c" * 64, T - 4000)


def item():
    return {"request": {"target_start_ms": T, "primary": {"symbol": BTC}, "horizon_seconds": 900}}


def side(x):
    f = Frozen()
    p = m.forecast(f, item(), x, "c" * 64, T - 4000)
    return f.policy.decide(p, Portfolio((), 1, D(10)), f.capability).side


def test_risk():
    x = Frozen().predict({"target_start_ms": T})
    assert side(x) == "long"
    assert side(x | {"q05_bps": -101}) == "flat"
    assert side(x | {"return_bps": -0.6}) == "flat"
    with pytest.raises(Rejected):
        side(x | {"q95_bps": -20})


@pytest.mark.postgres
def test_open_market_rotation_and_receipts(pg_db, venues, clock, tmp_path, monkeypatch):
    # 标的仅来自本次交易所夹具，追加三个非旧名单目标，一币故意制造坏回执。
    for base in ("LTC", "NEAR", "TRX", "ZRX"):
        venues.products.append(
            dict(
                venues.products[0],
                instFamily=base + "-USDT",
                ctValCcy=base,
                instId=base + "-USDT-SWAP",
            )
        )
    frozen = install(venues, monkeypatch, clock, tmp_path)
    original = frozen.batch

    def batch(items, proof):
        result = original(items, proof)
        if ETH in result:
            result[ETH]["symbol"] = BTC
        return result

    frozen.batch = batch
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        assert s.connect()["canFifteen"]
        with pytest.raises(Rejected):
            s.fifteen_minute(Event(), frozen.digest)
        v = s.fifteen_minute(Event(), frozen.digest, policy_digest=frozen.policy.digest, seats=5)
        assert v["fifteenEligible"] == 8
        clock[0] = T - 4200
        v = s.tick()
        assert v["fifteenPredicted"] == 7 and v["fifteenSkipped"] == 1
        assert not venues.posts
        for n in range(9):
            clock[0] = T + 500 + n * 1300
            v = s.tick()
            assert len(venues.positions) <= 5
        held = set(venues.positions)
        assert len(held) == 5 and ETH not in held and set(venues.protection) == held, (
            v.get("experimentStatus"),
            v.get("fault"),
            v.get("reason"),
            held,
        )
        assert v["portfolio"]["limit"] == 5
        assert len(venues.posts) == 5
        assert BTC in held
        frozen.directions[BTC] = False
        clock[0] = T + m.STEP - 30000
        s.tick()
        clock[0] = T + m.STEP - 4200
        s.tick()
        for n in range(6):
            clock[0] = T + m.STEP + 500 + n * 1400
            v = s.tick()
            assert len(venues.positions) <= 5
        assert (
            len(venues.positions) == 5
            and BTC not in venues.positions
            and len(set(venues.positions) - held) == 1
        ), (v.get("reason"), v.get("experimentStatus"), v.get("fault"), venues.positions.keys())
        assert len(venues.posts) == 7 and venues.posts[5][1]["reduceOnly"] is True
        assert set(venues.protection) == set(venues.positions)
        s.pause()
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        v = s.connect()
        assert v["intentPolicy"]["digest"] == frozen.policy.digest and v["resumeExits"], v
        s.fifteen_minute(Event(), frozen.digest, fast_finish=True)
        for n in range(12):
            clock[0] += 1000
            if s.tick()["state"] == "ended":
                break
        assert not venues.positions and not venues.protection
        assert all(x[1]["reduceOnly"] for x in venues.posts[7:])
        assert len({x[1]["clOrdId"] for x in venues.posts}) == 12


@pytest.mark.postgres
async def test_finder_intent_confirmation(pg_db, venues, clock, monkeypatch, tmp_path, keychain):
    from autosali.control import demo

    policy = install(venues, monkeypatch, clock, tmp_path)
    monkeypatch.setattr(
        demo.DemoController, "_official", staticmethod(lambda v: v["source"] == "fixture")
    )
    monkeypatch.setattr(demo, "PERIOD", 0.12)
    async with multi.socket(pg_db, tmp_path, monkeypatch) as request:
        assert (await request(**multi.CONFIG, revision=(await multi.settled(request))["revision"]))[
            "ok"
        ]
        v = await multi.settled(request)
        cmd = {
            "op": "demoFifteen",
            "model": m.MODEL,
            "contract": m.CONTRACT,
            "confirmed": True,
            "revision": v["revision"],
            "modelDigest": policy.digest,
        }
        assert v["canFifteen"] and not (await request(**cmd))["ok"]
        for bad in [True, 0, 6, "5", 3.5]:
            assert not (
                await request(**cmd, strategySha256=policy.policy.digest, strategyLimit=bad)
            )["ok"]
        cmd.update(strategySha256=policy.policy.digest, strategyLimit=3)
        budget = {"fullBudget": True, "sizingSha256": m.exploration.CASH}
        for extra in [
            budget,
            {"reviewSha256": m.exploration.DYNAMIC_REVIEW},
            dict(budget, reviewSha256=m.DYNAMIC, notionalPercent=10),
            dict(budget, reviewSha256=m.DYNAMIC, sizingSha256=m.exploration.SIZING),
        ]:
            assert not (await request(**cmd, **extra))["ok"]
        cmd.update(**budget, reviewSha256=m.DYNAMIC)
        assert (await request(**cmd))["ok"]
        v = await multi.settled(request)
        assert v["state"] == "running" and v["intentPolicy"]["limit"] == 3, v
        assert v["fullBudget"] and v["reviewSha256"] == m.DYNAMIC
        assert v["fifteenScannedAt"] and len(v["fifteenRows"]) == 4
        assert not (await request(**cmd))["ok"]
        clock[0] = T - 4200
        async with asyncio.timeout(5):
            while (await multi.settled(request)).get("fifteenPredicted") != 4:
                await asyncio.sleep(0.05)
        clock[0] = T + 800
        async with asyncio.timeout(8):
            while True:
                v = await multi.settled(request)
                if not v["pending"] and len(venues.positions) == 3:
                    break
                await asyncio.sleep(0.05)
        assert v["portfolio"]["limit"] == 3 and len(venues.posts) == 3
        multi.redacted(v)
        assert (
            await request(op="demoEnd", confirmed=True, finishNow=True, revision=v["revision"])
        )["ok"]
        assert (await multi.settled(request))["state"] == "ended"
        assert not venues.positions and not venues.protection


@pytest.mark.postgres
@pytest.mark.parametrize("advance", [m.STEP, 30000, 10000, 4200])
def test_immediate_market_scan_even_when_too_late(
    pg_db, clock, venues, tmp_path, monkeypatch, advance
):
    f = install(venues, monkeypatch, clock, tmp_path)
    clock[0] = T - advance
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        v = s.fifteen_minute(
            Event(), f.digest, policy_digest=f.policy.digest, seats=1, mode=m.SINGLE
        )
        assert v["fifteenScannedAt"] == T - advance and v["fifteenScanned"] >= 4
        assert v["fifteenPreview"] == (advance <= 10000)
        assert not venues.posts
        if advance <= 10000:
            assert v["fifteenRows"] == []
            clock[0] = T
            v = s.tick()
            assert v["fifteenScannedAt"] == T and not v["fifteenPreview"]
        assert len(v["fifteenRows"]) == 4 and v["fifteenEligible"] == 4
        assert not venues.posts
        if advance == 30000:
            assert v["fifteenReady"] == v["fifteenLoaded"] == 4
            clock[0] = T - 4200
            assert all(item["action"] == "enter" for item in s.tick()["fifteenRows"])
            clock[0] = T + 500
            s.tick()
            s.tick()
            for offset in [-30000, -4200, 500]:
                clock[0] = T + m.STEP + offset
                s.tick()
            assert len(venues.posts) == 2 and venues.posts[-1][1]["reduceOnly"]


def prepare_policy(monkeypatch, venues, clock, tmp_path, rule):
    monkeypatch.setattr(Frozen, "policy", rule)
    f = install(venues, monkeypatch, clock, tmp_path)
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
    original = f.batch
    f.signal = (0.60, 25.0)

    def batch(items, proof):
        rows = original(items, proof)
        for symbol, row in rows.items():
            prob, bps = f.signal if symbol == BTC or len(venues.products) == 5 else (0.5, 0.0)
            row.update(probability_up=prob, return_bps=bps, q95_bps=55.0, q05_bps=-55.0)
        return rows

    f.batch = batch
    return f


def submit_window(s, clock, index, steps=2):
    for offset in [-30000, -4200, *(500 + n * 1300 for n in range(steps))]:
        clock[0] = T + index * m.STEP + offset
        v = s.tick()
    return v


@pytest.mark.postgres
@pytest.mark.parametrize("five", [True])
@pytest.mark.parametrize(
    "target,cap,minimum,maximum",
    [
        (m.exploration.FULL, 2500, 9500, 10000),
        (m.exploration.FULL, 500, 2400, 2500),
        (15, 2500, 1450, 1500),
    ],
)
def test_fractional_and_full_seats(
    pg_db, clock, venues, tmp_path, monkeypatch, five, target, cap, minimum, maximum
):
    rule = replace(
        Frozen.policy,
        engine="probability-mean.v1",
        targetBps=cap,
        longProbBps=5500,
        shortProbBps=4500,
    )
    f = prepare_policy(monkeypatch, venues, clock, tmp_path, rule)
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        v = s.fifteen_minute(
            Event(),
            f.digest,
            policy_digest=rule.digest,
            seats=5,
            mode=m.DYNAMIC,
            target_percent=target,
        )
        assert v["fifteenEligible"] == 5
        v = submit_window(s, clock, 0, 9)
        assert len(venues.positions) == len(venues.protection) == 5, (
            v.get("experimentStatus"),
            v.get("fault"),
            v.get("reason"),
        )
        assert minimum < D(v["portfolio"]["gross"]) <= maximum
        assert all(
            abs(D(row["pos"])) <= D(v["account"]["equity"]) * cap / 10000
            for row in venues.positions.values()
        )
        assert len(venues.posts) == 5
        s.pause()
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        v = s.connect()
        assert v["resumeExits"] and v["reviewSha256"] == m.DYNAMIC
        assert m.exploration.target_of(v) == target
        s.fifteen_minute(Event(), f.digest, fast_finish=True)
        for _ in range(12):
            clock[0] += 1000
            if s.tick()["state"] == "ended":
                break
        assert not venues.positions and not venues.protection
        assert all(order[1]["reduceOnly"] for order in venues.posts[5:])


@pytest.mark.postgres
@pytest.mark.parametrize("case", ["weak", "reverse", "strict", "plain"])
def test_dynamic_hold_and_new_window_after_exit(pg_db, clock, venues, tmp_path, monkeypatch, case):
    rule = replace(
        Frozen.policy,
        engine="probability-mean.v1",
        targetBps=2500,
        longProbBps=5500,
        shortProbBps=4500,
    )
    f = prepare_policy(monkeypatch, venues, clock, tmp_path, rule)
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        mode = {"strict": m.STRICT, "plain": m.ROLLING}.get(case, m.DYNAMIC)
        if case == "strict":
            f.signal = (0.60, 0.5)
        s.fifteen_minute(Event(), f.digest, policy_digest=rule.digest, seats=1, mode=mode)
        v = submit_window(s, clock, 0)
        if case == "strict":
            assert not venues.posts and v["experimentStatus"] == m.review.SKIP
            return
        assert list(venues.positions) == [BTC], (v.get("experimentStatus"), v.get("fault"))
        f.signal = (0.41, -1.0) if case == "reverse" else (0.501, 0.1)
        if case == "weak":
            for step in (1, 2):
                v = submit_window(s, clock, step)
                assert len(venues.posts) == 1 and v["portfolio"]["items"][0]["extensions"] == step
                assert s._state["book"][BTC]["weakWindows"] == step
        v = submit_window(s, clock, 3 if case == "weak" else 1)
        assert len(venues.posts) == 2 and venues.posts[-1][1]["reduceOnly"] and not venues.positions
        if case == "reverse":
            assert BTC in s._state["settledExits"]
            f.signal = (0.61, 0.5)
            v = submit_window(s, clock, 2, 1)
            assert v["experimentStatus"] == m.review.WAIT_NET and len(venues.posts) == 2
            f.signal = (0.61, 35.0)
            v = submit_window(s, clock, 3)
            assert list(venues.positions) == [BTC] and len(venues.posts) == 3, v.get(
                "experimentStatus"
            )


def test_weak_reverse_only_inside_cost_buffer_and_safe_tail():
    # 轻微反向即使达到较低开仓门槛，也先比较换向成本。不能突破尾部限制或复用退出意图。
    rule = replace(Frozen.policy, engine="probability-mean.v1", longProbBps=5050, shortProbBps=4950)
    f = Frozen()
    data = f.predict({"target_start_ms": T}) | {"probability_up": 0.49, "return_bps": -0.5}
    p = m.forecast(f, item(), data, "c" * 64, T - 4000)
    book = Portfolio(((BTC, 400),), 1, D(12))
    assert rule.decide(p, book, f.capability).action == "exit"
    assert rule.decide(p, book, f.capability, weak_windows=0).action == "hold"
    assert rule.decide(p, book, f.capability, weak_windows=2).action == "exit"
    for change in [{"probability": D(".48")}, {"q05": D(-101)}, {"q95": D(101)}]:
        assert (
            rule.decide(replace(p, **change), book, f.capability, weak_windows=0).action == "exit"
        )


@pytest.mark.postgres
def test_flat_resume_requires_same_review_and_budget(pg_db, clock, venues, tmp_path, monkeypatch):
    f = install(venues, monkeypatch, clock, tmp_path)
    kwargs = {"policy_digest": f.policy.digest, "seats": 3, "mode": m.DYNAMIC, "target_percent": 15}
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.fifteen_minute(Event(), f.digest, **kwargs)
        s.pause()
        for change in [{"mode": m.STRICT}, {"target_percent": m.exploration.FULL}, {"seats": 2}]:
            with pytest.raises(Rejected):
                s.fifteen_minute(Event(), f.digest, **(kwargs | change))
        v = s.fifteen_minute(Event(), f.digest, **kwargs)
        assert v["notionalPercent"] == 15 and v["reviewSha256"] == m.DYNAMIC
        assert v["state"] == "running" and not venues.posts


def test_clock_gap_requires_a_second_real_read(monkeypatch):
    f = Frozen()
    slept = []
    monkeypatch.setattr(m.time, "sleep", slept.append)

    def turn(*readings):
        return list(m.issued_batch(f, [item()], {"digest": "c" * 64}, iter(readings).__next__, T))

    issued = T - 4400
    assert turn(issued - 33, issued)[0][1] == issued
    assert slept == [0.033]
    assert not turn(issued - 33, issued - 1)
    assert not turn(issued - 33, T)
    assert not turn(issued - 251)
    assert len(slept) == 3


@pytest.mark.postgres
@pytest.mark.parametrize("unfavorable", [1, 4])
def test_recheck_only_before_order(
    pg_db, clock, exchange, simulated, tmp_path, monkeypatch, unfavorable
):
    from autosali import demo_experiment_risk as risk

    original = risk.proposal
    batch = simulated.batch
    simulated.batch = lambda items, catalog: {BTC: batch(items, catalog)[BTC]}
    calls = []

    def quote(*args, **kwargs):
        calls.append(clock[0])
        if len(calls) <= unfavorable:
            raise risk.PriceDrift("标记价格偏离预测基准超过二十基点。")
        return original(*args, **kwargs)

    monkeypatch.setattr(risk, "proposal", quote)
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as session:
        assert session.connect()["canFifteen"]
        session.fifteen_minute(
            Event(), simulated.digest, policy_digest=simulated.policy.digest, seats=1
        )
        clock[0] = T - 4200
        outcome = session.tick()["fifteenOutcome"]
        assert outcome["predicted"] == outcome["entered"] == 1
        clock[0] = T + 500
        view = session.tick()
        assert view["fifteenOutcome"]["price"] == view["fifteenOutcome"]["rechecking"] == 1
        assert not exchange.posts and not view["pending"]
        assert not session._fifteen.round.consumed
        clock[0] += 4999
        session.tick()
        assert len(calls) == 1
        for i in range(1, 6):
            clock[0] = T + 500 + 5100 * i
            view = session.tick()
        assert len(calls) == min(4, unfavorable + 1)
        assert len(exchange.posts) == int(unfavorable == 1)
        assert not view["fifteenOutcome"]["rechecking"]
        assert view["fifteenOutcome"]["price"] == int(unfavorable == 4)
        assert bool(session._fifteen.round.consumed) == (unfavorable == 1)
        if unfavorable == 1:
            assert view["protection"]["verified"]
        clock[0] = T + m.MINUTE
        session.tick()
        assert len(exchange.posts) == int(unfavorable == 1)


def test_direction_counts_exclude_labels_repeated_and_skipped_intent():
    from autosali.demo_results import Results

    results = Results("isolated")
    base = {
        "kind": "forecast",
        "predictionKind": "fifteen_minute",
        "instId": BTC,
        "decisionUp": True,
        "targetStart": T,
    }
    for event in (
        base,
        base,
        dict(base, instId=ETH, decisionUp=False),
        dict(base, predictionKind="strategy_intent", targetStart=T + m.STEP),
        dict(base, predictionKind="fifteen_minute_label", targetStart=T + m.STEP),
    ):
        results.record(event)
    assert results.counts["predictedLong"] == results.counts["predictedShort"] == 1


def test_distinct_direction_score_probability_and_cost_evidence():
    f = Frozen()
    p = m.forecast(f, item(), f.predict({"target_start_ms": T}), "c" * 64, T - 4000)
    p = replace(p, probability=D("0.42"), score=D("0.6"), up=True, mean=D("0.5"))
    rule = replace(f.policy, engine="direction-mean.v1", coverCosts=False)
    check = rule.diagnostics(p, D(12))
    assert check["voteField"] == "decisionScore" and check["meanAfterCostBps"] == "-11.5"
    rule = replace(rule, engine="probability-mean.v1", coverCosts=True)
    check = rule.diagnostics(p, D(12))
    assert check["voteField"] == "probabilityUp" and not check["directionUp"]
    assert D(check["meanThresholdBps"]) == rule.floorBps + 12


@pytest.mark.postgres
def test_fifteen_missing_entry_and_partial_exit(pg_db, clock, venues, tmp_path, monkeypatch):
    """同场 900 秒组合先丢开仓回执和保护，再遇减仓部分成交，按真实会话入口收尾。"""
    rule = replace(
        Frozen.policy,
        engine="probability-mean.v1",
        targetBps=2500,
        longProbBps=5500,
        shortProbBps=4500,
    )
    f = prepare_policy(monkeypatch, venues, clock, tmp_path, rule)
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.fifteen_minute(Event(), f.digest, policy_digest=rule.digest, seats=1, mode=m.DYNAMIC)
        view = submit_window(s, clock, 0, 1)
        assert view["pending"] and view["fifteenUntil"] == f.capability.until
        key, order = next(iter(venues.orders.items()))
        original = venues.data["trade/order"]
        venues.data["trade/order"] = lambda r: (
            response([], code="51603") if r.url.params.get("clOrdId") == key else original(r)
        )
        venues.data["trade/orders-history"] = []
        venues.protection.clear()
        position = venues.positions[BTC].copy()
        clock[0] += 1300
        assert s.tick()["protectionAlerts"][BTC] and len(venues.posts) == 1
        venues.data["trade/orders-history"] = [dict(order, cTime=str(clock[0] - 1300))]
        clock[0] += 1300
        s.tick()
        assert len(venues.posts) == 2 and venues.posts[-1][1]["reduceOnly"]
        first = venues.orders[venues.posts[-1][1]["clOrdId"]]
        half = str(D(first["sz"]) / 2)
        first.update(state="canceled", accFillSz=half)
        venues.executions[first["ordId"]].update(fillSz=half)
        venues.positions[BTC] = dict(position, pos=half)
        clock[0] += 1300
        s.finish(immediate=True)
        assert len(venues.posts) == 3
        body = venues.posts[-1][1]
        assert body["reduceOnly"] and D(body["sz"]) == D(half)
        assert len({p[1]["clOrdId"] for p in venues.posts}) == 3
        clock[0] += 1300
        assert s.tick()["state"] == "ended"
        assert not s._state["fifteenDue"] and not venues.positions


@pytest.mark.postgres
def test_flat_publish_before_slow_read_then_reconcile_before_entry(
    pg_db, clock, exchange, simulated, tmp_path, monkeypatch
):
    """空仓连续采集，下一次账户查询会跨 T。签发不等查询，入场必须等。"""
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as session:
        assert session.connect()["canFifteen"]
        session.fifteen_minute(
            Event(), simulated.digest, policy_digest=simulated.policy.digest, seats=1
        )
        clock[0] = T - 11000
        assert session.tick()["fifteenReady"]
        read = session._read_account
        order = []

        def slow():
            assert session._state.get("fifteenLast") == T
            assert not exchange.posts
            order.append("read")
            clock[0] += 6400
            return read()

        def check(s, account, at):
            assert at == T + 2200
            assert s._view["lastAccountAt"] == at and account.flat()
            order.append("evaluate")

        monkeypatch.setattr(session, "_read_account", slow)
        monkeypatch.setattr(session._fifteen, "_entries", check)
        clock[0] = T - 4200
        view = session.tick()
        assert order == ["read", "evaluate"]
        assert view["fifteenOutcome"]["target"] == T and view["fifteenOutcome"]["registered"]
        assert not exchange.posts


@pytest.mark.postgres
def test_fifteen_account_read_hold_never_injects_three_minute_panel(
    pg_db, clock, venues, tmp_path, monkeypatch
):
    rule = replace(
        Frozen.policy,
        engine="probability-mean.v1",
        targetBps=2500,
        longProbBps=5500,
        shortProbBps=4500,
    )
    f = prepare_policy(monkeypatch, venues, clock, tmp_path, rule)
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.fifteen_minute(Event(), f.digest, policy_digest=rule.digest, seats=1, mode=m.DYNAMIC)
        before = submit_window(s, clock, 0)
        assert before["hasPosition"] and len(venues.posts) == 1
        original = venues.data["account/balance"]
        venues.data["account/balance"] = [
            {"details": [dict(multi.DETAIL, uTime=str(clock[0] + 250))]}
        ]
        hold = s.tick()
        assert hold["recoveryChecks"] == 0 and not hold["verified"]
        venues.data["account/balance"] = original
        first, recovered = s.tick(), s.tick()
        assert first["recoveryChecks"] == 1 and recovered["verified"]
        assert recovered["hasPosition"] and recovered["state"] == "running"
        for frame in (before, hold, first, recovered):
            assert frame["sessionId"] == before["sessionId"] and frame["horizonSeconds"] == 900
            for key in (
                "threePoints",
                "threeScan",
                "scanRows",
                "scanQueued",
                "scanWaiting",
                "publicFilters",
            ):
                assert frame.get(key) is None, key
        assert len(venues.posts) == 1
