"""验证近期页与历史页共用原始分钟核验，时间、数量、冲突均不能放宽。"""

from collections import Counter
from threading import Event

import pytest
from test_local_risk import T

from autosali.flow_market_feed import HISTORY, LENGTH, MINUTE, RECENT, STEP, Book, Public
from autosali.settings import Rejected

NAME = "BTC-USDT-SWAP"
SPEC = {
    "instId": NAME,
    "ctType": "linear",
    "ctVal": "1",
    "ctValCcy": "BTC",
    "ctMult": "1",
    "settleCcy": "USDT",
    "state": "live",
    "lotSz": "1",
    "minSz": "1",
    "tickSz": "1",
    "listTime": "1500000000000",
}


@pytest.fixture
def simulation():
    now = [T - STEP + 1000]
    feed = Public(Event())
    feed.clock = feed.sync = lambda: (now[0], 0)
    book = Book(feed)
    book.prepare(T, {NAME: SPEC})
    book.warm_end = T - STEP - MINUTE
    routes = Counter()

    def get(route, instId, bar, after, limit):
        assert instId == NAME and bar == "1m" and 0 < int(limit) <= 300
        routes[route] += 1
        return (
            [
                [str(int(after) - i * MINUTE), "1", "2", "1", "2", "2", "2", "3", "1"]
                for i in range(1, int(limit) + 1)
            ],
            now[0],
            0,
        )

    feed.get = get
    yield book, now, routes
    feed.close()


def test_identical_window_and_incremental_resume(simulation):
    book, now, routes = simulation
    book.warm(NAME)
    assert routes == {RECENT: 4, HISTORY: 6}
    actual = book.cache[NAME].copy()
    assert len(actual) == LENGTH - 15
    book.cache[NAME].clear()
    book.recent_fallbacks.add(NAME)
    book.warm(NAME)
    assert routes[HISTORY] == 16 and book.cache[NAME] == actual
    book.warm(NAME)
    assert routes[HISTORY] == 16
    now[0] = book.end + 2000
    tail = book.tail(NAME)
    assert len(tail[0]) == LENGTH and routes[RECENT] == 5
    book.prepare(T + STEP, {NAME: SPEC})
    now[0] = T + 1000
    book.warm_end = T - MINUTE
    book.warm(NAME)
    assert routes == {RECENT: 5, HISTORY: 16}


@pytest.mark.parametrize(
    "reason", ["公开行情限频 " + RECENT, "公开分钟页缺行或未到达", "匿名行情网络错误 " + RECENT]
)
def test_fallback_identical_time_range_and_cutoff(simulation, reason):
    book, now, routes = simulation
    get = book.feed.get
    attempts = []

    def fail(route, **kw):
        attempts.append(kw)
        if route == RECENT:
            raise Rejected(reason)
        return get(route, **kw)

    book.feed.get = fail
    book.warm(NAME)
    assert attempts[0] == attempts[1] and routes == {HISTORY: 10}
    book.cache[NAME].clear()
    now[0] = book.end - 20000
    with pytest.raises(Rejected, match="补尾"):
        book.warm(NAME)
    assert routes == {HISTORY: 10}


def test_bad_confirmation_and_conflict_cannot_fallback(simulation):
    book, _, routes = simulation
    get = book.feed.get

    def bad(route, **kw):
        rows, at, u = get(route, **kw)
        rows[0][-1] = "0"
        return rows, at, u

    book.feed.get = bad
    with pytest.raises(Rejected, match="收盘确认"):
        book.warm(NAME)
    assert not book.cache[NAME] and not routes[HISTORY]
    book.feed.get = get
    book.warm(NAME)
    from dataclasses import replace

    bar = next(iter(book.cache[NAME].values()))
    with pytest.raises(Rejected, match="修正"):
        book._insert(NAME, [replace(bar, close=bar.open)])
    assert book.conflicts[NAME] == bar.open_ms


def test_full_universe_cannot_drop_one_tail(simulation):
    book, _, _ = simulation
    book.names = tuple(f"X{i}-USDT-SWAP" for i in range(279))
    tails = dict.fromkeys(book.names[:-1], None)
    with pytest.raises(Rejected, match="末根行情与合约清单不一致"):
        book.packet(T, tails, {})
