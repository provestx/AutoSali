"""仅用内存公开 GET 和独立缓存，验证 900 秒会话的真实采集器。"""

import time
from collections import Counter
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
from test_account import swap

from autosali import demo_fifteen as fifteen
from autosali.demo_target_market import BTC, ETH, MINUTE, Market
from autosali.okx import features
from autosali.okx.demo import clock_error
from autosali.updates.replay_operators import _technical

MONTH = 1796083200000
T = MONTH + 735 * MINUTE
ALT = "AAVE-USDT-SWAP"
NAMES = [BTC, ETH, ALT, "SOL-USDT-SWAP", "XRP-USDT-SWAP", "BNB-USDT-SWAP", "LINK-USDT-SWAP"]
SNAPSHOT = SimpleNamespace(policy=SimpleNamespace(accepts=lambda *args: True), capability=None)


def until(check):
    end = time.monotonic() + 6
    while not check():
        assert time.monotonic() < end
        time.sleep(0.01)


def bars(symbol, end, count):
    rows = []
    for i in range(count):
        stamp = end - (i + 1) * MINUTE
        base = 100 + NAMES.index(symbol) * 30 + ((stamp - MONTH) // MINUTE) % 13
        rows.append(
            [
                str(stamp),
                str(base),
                str(base + 2),
                str(base - 3),
                str(base + 1),
                "1",
                "0.01",
                "1",
                "1",
            ]
        )
    return rows


class Feed(features.Features):
    def __init__(self):
        super().__init__(httpx.MockTransport(self.request), clock=self)
        self.at = T - 30000
        self.specs = dict.fromkeys(NAMES)
        self.products = [
            swap(n.split("-")[0], instFamily=n[:-5], uly=n[:-5], listTime="1600000000000")
            for n in NAMES
        ]
        self.calls = []
        self.hook = None
        self.valid = True

    def now(self):
        if not self.valid:
            raise clock_error("clock_expired")
        return self.at

    def request(self, req):
        assert req.method == "GET" and req.url.host == "openapi.okx.com"
        assert req.url.path == "/api/v5/market/history-candles"
        assert not any(k.startswith(("x-simulated", "ok-access")) for k in req.headers)
        q = req.url.params
        assert q["bar"] == "1m"
        symbol, end, count = q["instId"], int(q["after"]), int(q["limit"])
        assert 1 <= count <= 300
        self.calls.append((symbol, end, count))
        rows = bars(symbol, end, count)
        if self.hook:
            response = self.hook(symbol, end, count, rows)
            if response is not None:
                return response
        return httpx.Response(200, json={"code": "0", "data": rows})

    def begin(self, market, target=T, names=NAMES, held=()):
        self.demo_catalog = self.public_catalog = {
            "code": "0",
            "data": self.products,
            "received_ms": self.at,
        }
        prices = {n: (100 - i, 1, self.at) for i, n in enumerate(names)}
        market.begin(self, prices, len(prices), target, held, SNAPSHOT)
        return market

    def finish(self, market):
        market.thread.join(8)
        assert not market.thread.is_alive()
        return market.ready


@pytest.fixture
def feed(monkeypatch):
    monkeypatch.setattr(features, "INTERVAL", 0)
    return Feed()


def test_restart_month_exact_partial_tail_and_increment(feed, tmp_path):
    original = feed.begin(Market(tmp_path))
    first = feed.finish(original)
    assert first.keys() == set(NAMES) and not original.failed
    assert len(feed.calls) == 3 * len(NAMES) + 2
    assert not original.reused
    feed.calls.clear()
    restarted = feed.begin(Market(tmp_path))
    assert feed.finish(restarted) == first
    assert restarted.reused == set(NAMES)
    assert set(feed.calls) == {(BTC, T - MINUTE, 37), (ETH, T - MINUTE, 31)}
    feed.calls.clear()
    t = T + fifteen.STEP
    feed.at += fifteen.STEP
    feed.begin(restarted, t)
    result = feed.finish(restarted)
    assert len(result) == len(NAMES)
    assert sorted(n for n, _, k in feed.calls if k == 15) == sorted(NAMES)
    assert len(feed.calls) == len(NAMES) + 2
    for symbol, item in result.items():
        rows = [tuple(map(float, r[1:6])) for r in reversed(bars(symbol, t - MINUTE, 749))]
        assert item["prefix"]["technical"] == _technical(rows, 1) + _technical(rows, 3)
    feed.calls.clear()
    restored = feed.finish(feed.begin(Market(tmp_path), t))
    for name, data in result.items():
        assert restored[name]["prefix"] == data["prefix"]
        # 重载使用原接收时刻，但重新标注本次核验的就绪时刻。
        assert restored[name]["request"]["primary"]["bars"] == [
            dict(row, ready_ms=feed.at) for row in data["request"]["primary"]["bars"]
        ]
    assert len(feed.calls) == 2


@pytest.mark.parametrize("issue", ["corrupt", "other", "mode", "spec", "future", "month"])
def test_corrupt_or_mismatched_public_cache_is_a_miss(feed, tmp_path, issue):
    first = feed.finish(feed.begin(Market(tmp_path)))
    path = tmp_path / "public-1m-v1" / ALT / "1"
    t = T
    if issue == "corrupt":
        path.write_bytes(b"corrupt")
    elif issue == "other":
        path.write_bytes((path.parents[1] / BTC / "1").read_bytes())
    elif issue == "mode":
        path.parent.chmod(0o755)
    elif issue == "spec":
        feed.products[2]["tickSz"] = "0.1"
    elif issue == "future":
        feed.at -= 5000
    else:
        t += 31 * 1440 * MINUTE
        feed.at = t - 30000
    feed.calls.clear()
    restored = feed.finish(feed.begin(Market(tmp_path), t))
    assert restored.keys() == first.keys()
    fetched = [(n, k) for n, _, k in feed.calls if k not in (37, 31)]
    if issue in ("other", "corrupt"):
        assert fetched == [(ALT, 300)]
    elif issue in ("future", "month"):
        assert len(fetched) == 3 * len(NAMES)
    else:
        assert fetched == [(ALT, 300), (ALT, 300), (ALT, 134)]
    sample = [tuple(map(float, r[1:6])) for r in reversed(bars(ALT, t - MINUTE, 734))]
    assert restored[ALT]["prefix"]["technical"] == _technical(sample, 1) + _technical(sample, 3)


def test_late_window_partial_checkpoint_and_next_window(feed, tmp_path):
    def jump(symbol, end, count, rows):
        if symbol == ALT and end == MONTH + 300 * MINUTE:
            feed.at = T - 9000

    feed.hook = jump
    market = feed.begin(Market(tmp_path), names=[ALT])
    assert not feed.finish(market)
    assert market.series[ALT].next_open == MONTH + 300 * MINUTE
    view = {}
    run = SimpleNamespace(market=market, round=None)
    fifteen.Run._progress(run, view, T, feed.at)
    assert view["fifteenFailed"] == 0 and view["fifteenDeferred"] == 1
    assert view["fifteenRows"][0]["deferred"]
    feed.hook = None
    feed.calls.clear()
    feed.at = T + fifteen.STEP - 30000
    fresh = feed.begin(Market(tmp_path), T + fifteen.STEP, [ALT])
    assert feed.finish(fresh).keys() == {ALT}
    assert [k for s, _, k in feed.calls if s == ALT] == [300, 149]


def test_slow_page_does_not_hold_up_other_symbols_or_exit(feed, tmp_path):
    blocked, release = Event(), Event()

    def slow(symbol, end, count, rows):
        if symbol == ALT and not blocked.is_set():
            blocked.set()
            release.wait(6)

    feed.hook = slow
    market = feed.begin(Market(tmp_path), held=[ALT])
    try:
        assert blocked.wait(2)
        until(lambda: len(market.ready) == len(NAMES) - 1)
        assert ALT not in market.ready
        market.close()
        assert market.stop.is_set()
    finally:
        release.set()
        feed.finish(market)
    assert ALT not in market.ready


def test_recover_clock_and_only_retry_missing_page(feed, tmp_path):
    feed.valid = False
    failures = Counter()

    def interrupt(symbol, end, count, rows):
        if symbol == ALT and end == MONTH + 600 * MINUTE and not failures[symbol]:
            failures[symbol] += 1
            rows[0][8] = "0"

    feed.hook = interrupt
    market = feed.begin(Market(tmp_path))
    time.sleep(0.25)
    assert market.thread.is_alive() and not feed.calls
    feed.valid = True
    assert feed.finish(market).keys() == set(NAMES)
    assert [k for n, _, k in feed.calls if n == ALT] == [300, 300, 300, 134]
    assert not market.failed


def test_rate_limit_is_shared_and_freeze_is_still_enforced(feed, tmp_path):
    def throttle(symbol, end, count, rows):
        return httpx.Response(429)

    feed.hook = throttle
    market = feed.begin(Market(tmp_path))
    until(lambda: feed.until > time.monotonic())
    time.sleep(0.3)
    assert len(feed.calls) <= features.BATCH
    feed.at = T - 10000
    assert not feed.finish(market)
    assert not market.loaded


def test_warm_then_confirm_last_minute_and_recheck_references(feed, tmp_path):
    feed.at = T - 191000
    market = feed.begin(Market(tmp_path))
    until(lambda: len(market.warm) == len(NAMES))
    assert not market.ready
    run = SimpleNamespace(market=market, round=None)
    view = {}
    fifteen.Run._progress(run, view, T, feed.at)
    assert view["fifteenWarm"] == len(NAMES) and view["fifteenReady"] == 0
    assert all(item.get("warm") for item in view["fifteenRows"])
    feed.calls.clear()
    feed.at = T - 30000
    assert set(feed.finish(market)) == set(NAMES)
    assert sorted(k for _, _, k in feed.calls) == [3] * len(NAMES) + [31, 37]


def test_truncated_month_is_not_equivalent():
    # 同样的平盘尾段，完整月初上行历史的 DMI 仍与从平盘开始的 DMI 不同。
    history = [(float(i),) * 4 + (1.0,) for i in range(1, 241)]
    tail = [history[-1]] * 1800
    assert _technical(history + tail, 3)[-1] == 1
    assert _technical(tail, 3)[-1] == 0


def test_broken_reference_only_blocks_dependent_symbols(feed, tmp_path):
    def damage(symbol, end, count, rows):
        if symbol == ETH and count == 31:
            rows[0][8] = "0"

    feed.hook = damage
    market = feed.begin(Market(tmp_path), names=[BTC, ETH, ALT])
    # ETH 的辅助行情来自 BTC，独立于另两个目标所需的 ETH 辅助短窗。
    until(lambda: ETH in market.ready)
    assert feed.finish(market).keys() == {ETH}
    assert set(market.failed) == {BTC, ALT}


def test_clock_refresh_during_http_does_not_advance_or_abort_symbol(feed, tmp_path):
    interruptions = []

    def expire(symbol, end, count, rows):
        if symbol == ALT and not interruptions:
            interruptions.append(end)
            raise clock_error("clock_expired")

    feed.hook = expire
    market = feed.begin(Market(tmp_path), names=[ALT])
    assert feed.finish(market).keys() == {ALT}
    assert [k for n, _, k in feed.calls if n == ALT] == [300, 300, 300, 134]
    assert not market.failed
