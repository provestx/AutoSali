"""只替换匿名 HTTP 与时钟。无需账户、真实市场数据或模型。"""

from collections import Counter
from dataclasses import replace
from threading import Event

import httpx
import pytest
from test_warm_routes import NAME, SPEC, T

from autosali.flow_checkpoint import Cache
from autosali.flow_history_feed import _Asset
from autosali.flow_market_feed import (
    FEES,
    HISTORY,
    HOUR,
    LENGTH,
    MINUTE,
    RECENT,
    STEP,
    Book,
    Public,
)
from autosali.settings import Rejected


@pytest.fixture
def market(tmp_path):
    now = [T - STEP + 1000]
    feed = Public(Event())
    feed.clock = feed.sync = lambda: (now[0], 0)
    calls = Counter()
    rate = ["0.0001"]

    def get(route, instId, after, **kw):
        calls[route] += 1
        after = int(after)
        if route == FEES:
            rows = [
                {
                    "instId": instId,
                    "instType": "SWAP",
                    "fundingTime": str(k),
                    "fundingRate": "0.0001",
                    "realizedRate": rate[0],
                    "formulaType": "withRate",
                    "method": "current_period",
                }
                for k in range(
                    (after - 1) // (8 * HOUR) * 8 * HOUR,
                    int(kw.get("before", after - 35 * HOUR)),
                    -8 * HOUR,
                )
            ]
        else:
            rows = [
                [str(after - i * MINUTE), "1", "2", "1", "2", "2", "2", "3", "1"]
                for i in range(1, int(kw["limit"]) + 1)
            ]
        return rows, now[0], 0

    feed.get = get

    def create(t=T, spec=SPEC):
        b = Book(feed)
        b.store = Cache(tmp_path)
        b.prepare(t, {NAME: spec})
        b.warm_end = t - STEP - MINUTE
        return b

    yield create, now, calls, rate
    feed.close()


def collect(book):
    fees, errors, gaps = book.collect(None, None)
    assert not gaps and not errors and len(fees) == 1
    assert len(book.cache[NAME]) == LENGTH - 15
    return fees[NAME]


def test_restart_and_roll_keep_actual_times_and_force_new_tail(market):
    create, now, calls, _ = market
    book = create()
    reads, cal = collect(book)
    assert calls == {RECENT: 4, HISTORY: 6, FEES: 2}
    now[0] = book.end + 1500
    book.tail(NAME)
    book.flush()
    for t in (T + STEP, T + 2 * STEP):
        now[0] = t - STEP + 1000
        if t == T + STEP:
            book = create(t)
        else:
            book.prepare(t, {NAME: SPEC})
            book.warm_end = t - STEP - MINUTE
        calls.clear()
        again, current = collect(book)
        assert current.received_ms > cal.received_ms and reads == again
        assert book.hits[NAME] == LENGTH - 15 and book.fee_hits == {NAME}
        assert calls == {FEES: 1}
        now[0] = book.end + 1500
        assert book.tail(NAME)[3] == now[0]
        assert calls == {FEES: 1, RECENT: 1}
        book.flush()


def test_legacy_asset_only_reuses_verified_window_and_splits_holes(market):
    create, now, calls, _ = market
    old = create()
    old.store = None
    old.warm(NAME)
    book = create()
    asset = _Asset(SPEC)
    asset.bars = old.cache[NAME].copy()
    a, b, c, d = [book.first + i * MINUTE for i in (1, 3, 5, 7)]
    del asset.bars[a]
    asset.bars[b] = replace(asset.bars[b], ready_ms=now[0] + 10000)
    asset.bars[c] = replace(asset.bars[c], received_ms=c + MINUTE, uncertainty_ms=1)
    asset.bars[d] = replace(asset.bars[d], symbol="ETH-USDT-SWAP")
    asset.rechecked = {T: (T, 0)}
    assert book.store.checkpoint(asset)
    calls.clear()
    collect(book)
    assert calls == {HISTORY: 4, FEES: 2}
    assert book.hits[NAME] == LENGTH - 19
    assert book.cache[NAME] == old.cache[NAME]
    assert not book.edges and not book.fee_hits


def test_conflict_corruption_spec_and_foreign_settlements(market):
    create, now, calls, rate = market
    book = create()
    collect(book)
    book = create()
    rate[0] = "0.0002"
    with pytest.raises(Rejected, match="更正"):
        book.funding(NAME)
    rate[0] = "0.0001"
    old = create()
    old.store.restore_minutes(old, NAME, now[0])
    ts, bar = next(iter(old.cache[NAME].items()))
    asset = _Asset(SPEC)
    asset.bars[ts] = replace(bar, close=bar.open)
    assert book.store.checkpoint(asset)
    _, _, gaps = book.collect(None, None)
    assert "冲突" in gaps[NAME]
    book.store._path(["bars", SPEC]).unlink()
    assert "冲突" in create().collect(None, None)[2][NAME]
    book.store._path(["live-minutes", SPEC]).write_bytes(b"bad")
    book.store._path(["live-settled", SPEC]).write_bytes(b"bad")
    for spec in (SPEC, SPEC | {"tickSz": "0.5"}):
        fresh = create(spec=spec)
        calls.clear()
        collect(fresh)
        assert not fresh.hits[NAME] and calls == {RECENT: 4, HISTORY: 6, FEES: 2}


def test_partial_failure_saves_pages_and_no_new_send_after_cutoff(market):
    create, now, calls, _ = market
    b = create()
    normal = b.feed.get

    def fail(route, **kw):
        if route == HISTORY:
            raise Rejected("匿名行情网络错误 " + route)
        return normal(route, **kw)

    b.feed.get = fail
    with pytest.raises(Rejected):
        b.warm(NAME)
    b.feed.get = normal
    calls.clear()
    fresh = create()
    collect(fresh)
    assert fresh.hits[NAME] == 1200
    assert calls == {HISTORY: 6, FEES: 2}
    now[0] = b.end - 10000
    assert create().collect(None, None)[2]
    assert calls == {HISTORY: 6, FEES: 2}


def test_pacing_per_symbol_and_deadline_recheck(monkeypatch):
    from autosali import flow_market_feed as mod

    ms = [T]
    monkeypatch.setattr(mod, "ticks", lambda: ms[0])
    feed = Public(Event())
    feed.clock = feed.sync = lambda: (ms[0], 0)
    feed.wait = lambda delay: ms.__setitem__(0, ms[0] + max(0, delay))
    sends = []

    def send(*a, **kw):
        sends.append(ms[0])
        return httpx.Response(200, json={"code": "0", "data": [{}]})

    feed.client.get = send
    try:
        for name in (NAME, "ETH-USDT-SWAP", NAME):
            feed.get(FEES, instId=name)
        assert sends == [T, T + 35, T + 220]
        feed.budget.deadline = T + 400
        with pytest.raises(Rejected, match="截止"):
            feed.get(FEES, instId=NAME)
        assert len(sends) == 3
    finally:
        feed.close()


def test_overlapping_stages_and_bound_queue(market):
    create, now, _calls, _ = market
    b = create()
    start, finish = Event(), Event()
    warm, funding = b.warm, b.funding

    def hold(name):
        start.set()
        assert finish.wait(3)
        return funding(name)

    def overlap(name):
        assert start.wait(3)
        finish.set()
        return warm(name)

    b.funding, b.warm = hold, overlap
    collect(b)
    attempts = []

    def expire(key):
        attempts.append(key)
        now[0] = b.end
        raise Rejected("行情采集截止")

    _, errors = b.feed.batch(expire, range(279), b.end - 20000)
    assert len(errors) == 279 and 1 <= len(attempts) <= b.feed.width
    assert all(error == "行情采集截止" for error in errors.values())


def test_wrong_spec_and_failed_atomic_write_keep_previous_data(market, monkeypatch):
    create, now, _, _ = market
    book = create()
    collect(book)
    path = book.store._path(["live-minutes", SPEC])
    original = path.read_bytes()
    with monkeypatch.context() as m:

        def full(*args):
            raise OSError("full")

        m.setattr("autosali.flow_checkpoint.os.replace", full)
        now[0] = book.end + 2000
        book.tail(NAME)
        book.flush()
        assert NAME in book.write_errors and path.read_bytes() == original
        assert len(list(path.parent.iterdir())) == 2
    path.chmod(0o644)
    fresh = create()
    fresh.store.restore_minutes(fresh, NAME, now[0])
    assert not fresh.cache[NAME]


def test_calendar_rollover_requires_new_detail(market):
    create, now, calls, _ = market
    original = create()
    collect(original)
    now[0] += HOUR
    b = create(T + HOUR)
    calls.clear()
    reads, cal = b.funding(NAME)
    assert cal.expected_ms[-1] == T and reads[0].value.funding_ms == T
    assert calls[FEES] == 2 and not b.fee_hits


def test_late_reply_does_not_qualify_and_calendar_cannot_drop_known_date(market):
    create, now, _, _ = market
    b = create()
    reads, cal = collect(b)
    expected = cal.expected_ms[1:]
    verify = {
        item.value.funding_ms: item.value.realized_rate
        for item in reads
        if item.value.funding_ms in expected
    }
    with pytest.raises(Rejected, match="时点发生更正"):
        b.store.settled(SPEC, T - 25 * HOUR, T - HOUR, expected, verify, now[0])

    def late(*args, **kwargs):
        now[0] += 500
        return httpx.Response(200, json={"code": "0", "data": [{}]})

    b.feed.client.get = late
    b.feed.budget.deadline = now[0] + 500
    with pytest.raises(Rejected, match="截止"):
        b.feed._get(RECENT, {"instId": NAME})


def test_restart_preserves_packet_and_independent_fresh_tail(market):
    create, now, calls, _ = market
    catalog = {
        coin + "-USDT-SWAP": SPEC | {"instId": coin + "-USDT-SWAP", "ctValCcy": coin}
        for coin in ("BTC", "ETH", "SOL", "XRP")
    }
    feed = create().feed
    original = feed.get

    def active(route, **kw):
        rows, at, u = original(route, **kw)
        if route != FEES:
            for row in rows:
                row[5:8] = ["20000", "20000", "30000"]
        return rows, at, u

    feed.get = active

    def capture():
        now[0] = T - STEP + 1000
        b = create()
        b.prepare(T, catalog)
        fees, errors, gaps = b.collect(None, None)
        assert not errors and not gaps
        now[0] = b.end + 1500
        tails = {name: b.tail(name) for name in catalog}
        packet = b.packet(T, tails, fees)
        b.flush()
        return packet

    cold = capture()
    calls.clear()
    restarted = capture()
    assert cold == restarted and cold[2] == tuple(catalog)
    assert calls == {RECENT: 4, FEES: 4}
