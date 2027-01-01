"""真实授时算法和调度，替代网络与时钟，无账户。"""

from threading import Event, Lock

import httpx
import pytest
from test_local_risk import PIN, T

from autosali import flow_market_feed as market
from autosali.flow_market import FlowMarket
from autosali.flow_market_feed import STEP, Public
from autosali.flow_market_tape import Tape
from autosali.okx import demo_clock
from autosali.settings import Rejected
from autosali.updates.payload import decode


@pytest.fixture
def clock(monkeypatch):
    ms = [T - 72000]
    monkeypatch.setattr(market, "ticks", lambda: ms[0])
    monkeypatch.setattr(demo_clock, "ticks", lambda: ms[0])
    monkeypatch.setattr(market, "now_ms", lambda: ms[0])
    feed = Public(Event())
    feed.wait = lambda delay: ms.__setitem__(0, ms[0] + max(0, delay))
    events = []

    def get(*args, **kw):
        action = events.pop(0) if events else 0
        if action == "offline":
            raise httpx.ReadTimeout("offline")
        ms[0] += action
        return httpx.Response(200, json={"code": "0", "data": [{"ts": str(ms[0])}]})

    monkeypatch.setattr(feed.client, "get", get)
    feed.sync()
    yield feed, ms, events
    feed.close()


@pytest.mark.parametrize("failure", ["offline", 2100])
def test_refresh_recovers_only_with_new_consensus(clock, failure):
    feed, ms, events = clock
    events.append(failure)
    old = feed.time.anchor
    now, u = feed.sync(force=True, deadline=T - 11000)
    assert now == ms[0] and now + u < T - 11000
    assert feed.time.anchor != old and feed.clock_retries == 1 and feed.requests == 7


def test_cutoff_and_invalid_time(clock):
    feed, ms, events = clock
    events.append("offline")
    with pytest.raises(Rejected, match="截止"):
        feed.sync(force=True, deadline=ms[0] + 300)
    assert feed.clock_retries == 0
    ms[0] += 60000
    with pytest.raises(Rejected, match="clock_expired"):
        feed.clock()
    feed.time.wall = lambda: ms[0] + 31000
    with pytest.raises(Rejected, match="clock_window"):
        feed.sync(force=True)
    assert feed.clock_retries == 0


def test_outage_then_recovery(tmp_path, clock):
    feed, ms, events = clock
    m = FlowMarket.__new__(FlowMarket)
    m._feed, m._lock, m._stop, m._status = feed, Lock(), feed.stop, {}
    m._tape = Tape(tmp_path, PIN)
    rounds = []

    def slot(t):
        rounds.append(t)
        m._show(
            targetMs=t,
            recorded=0,
            issueTarget=0,
            history=96,
            historyUsed=96,
            valuation=True,
            mature=0,
            tailReady=0,
        )
        if t == T:
            events.extend(["offline"] * 4)
        feed.sync(force=True, deadline=t - 11000)
        m._show(status="observed", reason="已记录", recorded=t)

    def until(end):
        if end == T + 1000 and events:
            assert len(events) == 2
            with m._tape.connect() as db:
                assert db.execute("select count(*) from progress").fetchone()[0] == 1
            events.clear()
        ms[0] = end
        if end >= T + STEP + 1000:
            feed.stop.set()

    feed.until = until
    m._slot = slot
    m._loop()
    assert rounds == [T, T + STEP]
    with m._tape.connect() as db:
        first, second = [
            decode(row[0]) for row in db.execute("select data from progress order by t")
        ]
    assert first["clockRetries"] == 1 and first["clockError"] == "network"
    assert first["status"] == "blocked" and first["notRecorded"] and not first["issueTarget"]
    assert second["status"] == "observed" and not second["notRecorded"]
    assert not second["clockError"] and not second["clockRetries"]
