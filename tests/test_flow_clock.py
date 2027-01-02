"""离线时钟驱动真实调度与检查点消费。无账户、行情网络或委托。"""

import time
from threading import Event, Lock
from types import SimpleNamespace as NS

import pytest
from test_local_risk import PIN, T

from autosali import flow_history_feed
from autosali import flow_market as fm
from autosali.flow_market import ISSUE, MINUTE, STEP, FlowMarket
from autosali.flow_market_tape import Tape
from autosali.updates.payload import decode


@pytest.mark.parametrize("anchor", ["fresh", "missing", "expired"])
@pytest.mark.parametrize("fail_issue", [False, True, None])
def test_clock(tmp_path, monkeypatch, anchor, fail_issue):
    m = FlowMarket.__new__(FlowMarket)
    m._tape = Tape(tmp_path, PIN)
    m._lock, m._stop = Lock(), Event()
    m._first_live = m._worker = None
    m._baseline, m._status, m._prefix = {}, {}, {}
    m._journal = object(), time.monotonic()
    entered, release = Event(), Event()
    issues, records, rounds = [], [], []
    now = T - STEP + 1000

    def until(t):
        nonlocal now
        now = max(now, t)
        if t == T - MINUTE - 10000:
            assert entered.wait(2)
        if t == T + 1000 and not release.is_set():
            assert records == [T] and not issues and m._worker.is_alive()
            release.set()
            m._worker.join(3)
        if t == T + STEP - MINUTE - 10000:
            m._worker.join(3)
        if t == T + 2 * STEP - ISSUE:
            now = T + 2 * STEP
        if t == T + 2 * STEP + 1000:
            m._stop.set()
        if t > T + 3 * STEP:
            raise AssertionError("回放未终止")

    def prepare(t, catalog):
        if t > T:
            assert not m._status["warmKnown"] and not m._status["valuation"]
            assert m._status["issueTarget"] == 0 and not m._status["historyUsed"]
            rounds.append(m._last_round.copy())
        book.end = t - MINUTE
        feed.history_catalog = (t, (), catalog)

    def record(data, **proof):
        records.append(data["target_ms"])
        return PIN

    class History:
        hits = 0

        def __init__(self, book, cache):
            self.assets = {}
            self.target = book.end + MINUTE

        def collect(self, t, **kwargs):
            assert self.target == t
            if t == T:
                entered.set()
                assert release.wait(3)

        def q15(self, s):
            return {}

        def slot(self, s):
            return s

    # 第二轮收盘前第一次授时断网，仍须取得新锚才可走到签发。
    from autosali import flow_market_feed as market
    from autosali.okx import demo_clock
    from autosali.settings import Rejected

    monkeypatch.setattr(fm, "ticks", lambda: now)
    monkeypatch.setattr(market, "ticks", lambda: now)
    monkeypatch.setattr(demo_clock, "ticks", lambda: now)
    monkeypatch.setattr(market, "now_ms", lambda: now)
    public = market.Public(m._stop)
    samples = []

    def read(route, query):
        nonlocal now
        samples.append(now)
        if len(samples) == 1:
            raise Rejected("匿名行情网络错误 " + market.TIME)
        now += 1
        return [{"ts": str(now)}]

    def sync(**kw):
        if kw.get("force") and now == T + STEP - MINUTE - 10000:
            if anchor != "missing":
                start = now - (60094 if anchor == "expired" else 0)
                public.time.anchor = demo_clock.Anchor(start, start, 0, 0)
                public.time.valid = True
            result = public.sync(**kw)
            feed.clock_retries = public.clock_retries
            feed.clock_error = public.clock_error
            return result
        return now, 0

    attempts = []

    def catalog(t):
        attempts.append(t)
        if t == T + STEP and attempts.count(t) == 1:
            raise Rejected("匿名行情网络错误 public/instruments")
        return {"a": {}}

    public.wait = lambda delay: until(now + delay)
    public._get = read
    feed = m._feed = NS(
        sync=sync,
        clock=lambda: (now, 0),
        requests=0,
        until=until,
        catalog=catalog,
        wait=public.wait,
        current=dict,
        workers=public.workers,
        budget=public.budget,
        stop=public.stop,
        batch=lambda *a, **kw: ({}, {}),
        close=public.close,
        locks={},
        next={},
    )
    book = m._book = NS(
        prepare=prepare,
        specs={"a": {}},
        names=["a"],
        notice=lambda *a: None,
        edges={},
        conflicts={},
        cache={},
        collect=lambda *args: ({}, {}, {}),
        flush=lambda: None,
        write_errors=set(),
        recent_fallbacks=set(),
        hits={},
        fee_hits=set(),
        funding=None,
        tail=None,
        packet=lambda t, *a: (
            {"target_ms": t, "ready_ms": now, "uncertainty_ms": 0, "rows": {"BTC-USDT-SWAP": ()}},
            {},
            ["BTC-USDT-SWAP"],
            {},
        ),
    )

    def issue(journal, data, **kw):
        issues.append((data["target_ms"], set(kw["history"])))
        if fail_issue:
            raise Rejected("匿名行情网络错误 public/time")

    m._pair = NS(
        store=NS(_profile=lambda t: "p", _path=lambda p, t, k: tmp_path / f"{t}.{k}"),
        kernel=NS(marks=NS(digest=lambda x: PIN)),
        warm=lambda *a, **kw: b"prior",
        record=record,
        advance=lambda *a: b"next",
        published=None,
        issue=issue,
    )
    m._history = NS(baseline=lambda pair, s, slot, compute: s)
    monkeypatch.setattr(
        fm, "Public", lambda *a, **kw: NS(requests=0, sync=feed.sync, close=lambda: None)
    )
    monkeypatch.setattr(flow_history_feed, "History", History)
    from test_flow_rates import row

    def wait_for_sample(self, stamp):
        until(stamp)
        return True

    def read_current(report=None):
        if report is None:
            raise Rejected("匿名行情网络错误 public/funding-rate")
        target = ((now + STEP - 1) // STEP) * STEP
        stamp = now - (61000 if fail_issue is None else 40000)
        data = row(
            "BTC-USDT-SWAP",
            stamp,
            fundingTime=str(target),
            nextFundingTime=str(target + 8 * market.HOUR),
        )
        public.get = lambda *a, **kw: ([data], now, 0)
        return public.current(report)

    feed.current = read_current
    monkeypatch.setattr(fm.RateWindow, "_wait", wait_for_sample)
    m._loop()
    m._worker.join(3)
    with m._tape.connect() as db:
        rows = [decode(x[0]) for x in db.execute("select data from progress order by t")]
    assert len(rows) == 3, rows
    assert attempts == [T, T + STEP, T + STEP, T + 2 * STEP]
    assert rows[1]["readRecovered"] and rows[1]["readRetryPhase"] == "catalog"
    assert public.time.valid and public.time.anchor.midpoint >= T + STEP - MINUTE - 10000
    assert len(samples) == 4 and rows[1]["clockRetries"] == 1 and rows[1]["clockError"] == "network"
    assert records == [T, T + STEP]
    assert rows[1]["noticeIssue"] and rows[1]["costReads"]
    if fail_issue is None:
        assert not issues and rows[1]["missingCosts"] == 1 and rows[1]["recorded"] == T + STEP
        assert not rows[1]["issueTarget"] and rows[1]["phaseFailed"] == "observed"
        return
    assert rows[1]["missingCosts"] == 0 and rows[1]["validCosts"] == 1
    assert issues == [(T + STEP, set(range(T - 103 * STEP, T - 7 * STEP, STEP)))]
    assert rows[0]["historyUsed"] == 0 and rows[0]["issueTarget"] == 0
    assert rows[1]["historyUsed"] == 96 and rows[1]["issueTarget"] == (
        0 if fail_issue else T + STEP
    )
    assert rows[1]["recorded"] == T + STEP and not rows[1]["notRecorded"]
    if fail_issue:
        assert rows[1]["phaseFailed"] == "observed" and rows[1]["status"] == "blocked"
    assert rows[2]["notRecorded"] and rows[2]["missedDeadline"]
    assert rounds[0]["targetMs"] == T and not rounds[0]["valuation"]
    assert rounds[0]["historyUsed"] == 0 and not rounds[0]["issued"]
    assert rounds[1] == {
        "targetMs": T + STEP,
        "mature": 0,
        "history": 96,
        "historyUsed": 96,
        "issued": not fail_issue,
        "valuation": True,
    }
    assert m._status["skippedTarget"] == T + 2 * STEP and m._status["skippedReason"]
    assert m._last_round == rounds[1] and m.published is None
