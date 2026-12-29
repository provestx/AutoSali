"""独立模拟通路。所有账户、回执和市场请求均使用进程内 MockTransport。"""

from contextlib import closing
from threading import Event

import pytest
import test_demo_three as legacy
from test_demo_api import KEYS, response
from test_demo_session import records

from autosali import demo_fifteen as m
from autosali.demo_session import DemoSession
from autosali.okx import features
from autosali.settings import Rejected
from autosali.updates import deployment

clock, exchange, market = legacy.clock, legacy.exchange, legacy.market
T = 1796084100000


class Frozen:
    digest = "d" * 64
    monthly = True
    up = True

    def valid(self, t):
        return T <= t < T + 5 * m.STEP

    def predict(self, req):
        t = req["target_start_ms"]
        return {
            "target_start_ms": t,
            "target_end_ms": t + m.STEP,
            "horizon_seconds": 900,
            "symbol": m.BTC,
            "decision_up": self.up,
            "decision_score": 0.53 if self.up else 0.46,
            "probability_up": 0.49,
            "input_cutoff_utc_ms": t - 60000,
            "return_bps": 0.5 if self.up else -0.5,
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
def simulated(market, exchange, monkeypatch, clock):
    frozen = Frozen()
    monkeypatch.setattr(deployment, "load", lambda *args: frozen)
    monkeypatch.setattr(features, "INTERVAL", 0)
    old = exchange.transport.handler

    def feed(req):
        if "x-simulated-trading" in req.headers:
            assert req.headers["x-simulated-trading"] == "1"
            return old(req)
        assert req.method == "GET" and req.url.host == "openapi.okx.com"
        assert not any(k.startswith("ok-access") for k in req.headers)
        if req.url.path.endswith("instruments"):
            return response(exchange.products)
        assert req.url.path.endswith("history-candles")
        t = int(req.url.params["after"])
        return response(
            [
                [str(t - (i + 1) * 60000), "100", "101", "99", "100", "1", "1", "100", "1"]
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
        v = s.fifteen_minute(Event(), simulated.digest)
        assert v["state"] == "running" and not exchange.posts, v
        clock[0] = T - 4200
        v = s.tick()
        assert v["fifteenPoint"]["side"] == "long" and not exchange.posts, v
        clock[0] = T + 500
        v = s.tick()
        assert v["pending"] and len(exchange.posts) == 1, v
        assert exchange.posts[0][1]["instId"] == m.BTC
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
        {"symbol": m.ETH},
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
        m.forecast(f, {"target_start_ms": T}, lambda: T - 4000)


def test_risk():
    x = Frozen().predict({"target_start_ms": T})
    assert m.side(x) == "long"
    assert m.side(x | {"q05_bps": -101}) == "flat"
    assert m.side(x | {"return_bps": -0.6}) == "flat"
    with pytest.raises(Rejected):
        m.side(x | {"q95_bps": -20})
