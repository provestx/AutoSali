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


def test_early_sync_and_direct_expiry(clock):
    feed, ms, events = clock
    ms[0] = feed.time.anchor.midpoint + 60094
    with pytest.raises(Rejected, match="clock_expired"):
        feed.clock()
    assert feed.clock_age == 60094 and feed.clock_error == "clock_expired"
    events.append("offline")
    assert feed.sync()[0] == ms[0]
    assert feed.clock_retries == 1 and feed.clock_error == "network"


@pytest.mark.parametrize(
    "left,failures,ok", [(60000, 2, True), (5000, 2, False), (60000, 4, False)]
)
def test_wait_recovery_before_tail(clock, left, failures, ok):
    feed, ms, events = clock
    ms[0] = feed.time.anchor.midpoint + 40000
    end = ms[0] + left
    events.extend(["offline"] * failures)
    old = feed.time.anchor
    if ok:
        feed.until(end)
        assert ms[0] >= end and feed.time.anchor != old
    else:
        with pytest.raises(Rejected, match="network"):
            feed.until(end)
        assert feed.time.anchor == old
    assert feed.wait_recoveries == int(left > 10000)
    assert not events


def test_public_wall_jump_never_reuses_anchor(clock):
    feed, ms, _ = clock
    feed.time.wall = lambda: ms[0] + 500
    with pytest.raises(Rejected, match="clock_jump"):
        feed.sync()
    assert feed.clock_error == "clock_jump" and not feed.clock_retries


@pytest.mark.parametrize("jump", [500, 31000])
def test_wait_requires_new_samples_after_jump(clock, jump):
    feed, ms, _ = clock
    old = feed.time.anchor
    feed.time.wall = lambda: ms[0] + jump
    end = ms[0] + 1000
    if jump == 500:
        feed.until(end)
        assert feed.time.anchor != old and feed.requests == 6 and ms[0] >= end
    else:
        with pytest.raises(Rejected, match="clock_window"):
            feed.until(end)
        assert feed.time.anchor == old
    assert feed.wait_recoveries == 1


@pytest.mark.parametrize("route", [market.CATALOG, market.CURRENT])
def test_read_only_market_retry(clock, route):
    feed, ms, events = clock
    events.append("offline")
    rows, at, _ = feed.get(route)
    assert rows and at == ms[0] and feed.requests == 5
    events.extend(["offline", "offline"])
    with pytest.raises(Rejected, match="网络"):
        feed.get(route)
    assert feed.requests == 7


@pytest.mark.parametrize("missing", [False, True])
def test_no_budget_or_failed_consensus_never_renews(clock, missing):
    feed, ms, events = clock
    ms[0] += 61000
    if missing:
        feed.time.anchor = None
        feed.time.valid = False
    events.append("offline")
    with pytest.raises(Rejected, match="截止"):
        feed.sync(force=True, deadline=ms[0] + 20000, deadline_tick=ms[0] + 300)
    assert feed.clock_retries == 0
    attempts = []

    def inconsistent(route, query):
        attempts.append(1)
        ms[0] += 100
        if len(attempts) == 1:
            raise Rejected("匿名行情网络错误 " + market.TIME)
        return [{"ts": str(ms[0] + len(attempts) * 1500)}]

    feed._get = inconsistent
    with pytest.raises(Rejected, match="clock_consensus"):
        feed.sync(force=True, deadline=ms[0] + 20000, deadline_tick=ms[0] + 20000)
    assert len(attempts) == 4
    with pytest.raises(Rejected, match="clock_expired"):
        feed.clock()


def test_no_retry_after_registration(clock):
    feed, ms, _ = clock
    m = FlowMarket.__new__(FlowMarket)
    m._lock, m._stop, m._feed = Lock(), feed.stop, feed
    m._freeze_tick = ms[0] + 30000
    m._status = {"recorded": T, "status": "observed"}
    calls = []

    def read():
        calls.append(1)
        raise Rejected("匿名行情网络错误 " + market.CATALOG)

    with pytest.raises(Rejected):
        m._before_record(read, T)
    assert len(calls) == 1
