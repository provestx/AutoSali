"""独立模拟通路。所有账户、回执和市场请求均使用进程内 MockTransport。"""

import asyncio
from contextlib import closing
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
        assert (await request(**cmd))["ok"]
        v = await multi.settled(request)
        assert v["state"] == "running" and v["intentPolicy"]["limit"] == 3, v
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
