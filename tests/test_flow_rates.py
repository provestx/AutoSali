"""合成交易所时钟、公开费率与网络故障。没有账户或交易接口。"""

from decimal import Decimal
from threading import Event

import pytest
from test_local_risk import T

from autosali.flow_market_feed import CURRENT, HOUR, Public
from autosali.flow_rates import RateWindow
from autosali.settings import Rejected

NAMES = tuple(f"X{i}-USDT-SWAP" for i in range(556))
RANKS = NAMES[:42]


def row(name, stamp, **kw):
    return {
        "instId": name,
        "instType": "SWAP",
        "fundingTime": str(T),
        "ts": str(stamp),
        "nextFundingTime": str(T + 8 * HOUR),
        "settState": "settled",
        "fundingRate": "0.0001",
        "method": "current_period",
        "formulaType": "withRate",
        "minFundingRate": "-0.002",
        "maxFundingRate": "0.003",
    } | kw


@pytest.fixture
def market():
    feed = Public(Event())
    now = [T - 42000]
    feed.sync = feed.clock = lambda: (now[0], 0)
    window = RateWindow(feed, T)
    window.ranks = RANKS

    def wait(at):
        now[0] = at
        return True

    window._wait = wait
    yield feed, window, now
    feed.close()


def test_556_rows_42_ranked_age_at_target_and_critical_refresh(market):
    feed, window, now = market

    def read(route, instId):
        assert route == CURRENT and instId == "ANY"
        stamp = now[0] - 40000
        return [row(k, stamp) for k in NAMES] + [{"instId": "OTHER"}] * 290, now[0], 0

    feed.get = read
    with window:
        _, extra, metrics = window.finish(RANKS)
    assert len(extra) == 42 and set(extra.values()) == {Decimal(30)}
    first, last = metrics["costReads"]
    assert first["rows"] == 846 and first["missing"] == 42 and first["maxTargetAgeMs"] == 64000
    assert first["maxAgeMs"] == 40000 and first["gaps"] == {"目标时过期": 42}
    assert last["valid"] == 42 and last["maxTargetAgeMs"] == 54000
    assert metrics["missingCosts"] == 0


def test_network_then_partial_then_local_exclusions(market):
    feed, window, now = market

    def read(*a, **kw):
        if now[0] == T - 24000:
            raise Rejected("匿名行情网络错误 " + CURRENT)
        rows = [row(k, now[0] - 35000) for k in RANKS]
        rows[0]["ts"] = "bad"
        rows[1].pop("minFundingRate")
        rows[1].pop("maxFundingRate")
        rows[2]["ts"] = str(now[0] - 61000)
        rows[3]["nextFundingTime"] = str(T + 900000)
        rows.append(rows[4])
        if now[0] == T - 14000:
            rows[5]["ts"] = "bad"
        return rows, now[0], 0

    feed.get = read
    with window:
        _, extra, metrics = window.finish(RANKS)
    assert metrics["costReads"][0] == {"error": "网络"}
    assert len(metrics["costReads"]) == 3 and set(extra) == set(RANKS[5:])
    assert metrics["costGaps"] == {
        "字段或时点无效": 1,
        "缺费率上界": 1,
        "收件时过期": 1,
        "结算边界不明": 1,
        "重复": 1,
    }


@pytest.mark.parametrize("case", ["stale", "late", "conflict", "allfail", "boundary"])
def test_no_unverified_cost(market, case):
    feed, window, now = market

    def read(*a, **kw):
        at = now[0]
        if case == "allfail":
            raise Rejected("公开行情限频 " + CURRENT)
        if case == "late":
            at = window.deadline
        stamp = T - 60001 if case == "stale" else T - 60000
        high = "0.005" if case == "conflict" and at > T - 24000 else "0.003"
        return [row(k, stamp, maxFundingRate=high) for k in RANKS], at, 0

    feed.get = read
    with window:
        _, extra, metrics = window.finish(RANKS)
    assert len(extra) == (42 if case == "boundary" else 0)
    assert metrics["missingCosts"] == 42 - len(extra)


def test_pending_read_cannot_delay_or_fill_after_deadline(market):
    feed, window, now = market
    start, release = Event(), Event()

    def block(*a, **kw):
        start.set()
        assert release.wait(3)
        return [row(k, T - 30000) for k in RANKS], now[0], 0

    feed.get = block
    try:
        with window:
            assert start.wait(2)
            now[0] = window.deadline
            _, extra, metrics = window.finish(RANKS)
            assert not extra and metrics["costReads"] == [{"error": "截止"}]
    finally:
        release.set()
    window.task.result(timeout=2)
    assert not window.snapshots
