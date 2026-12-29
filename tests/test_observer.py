from decimal import Decimal as D
from unittest.mock import Mock

import pytest

from autosali.control.readiness import live_ranks, readiness
from autosali.market import HOUR
from autosali.models import Candle
from autosali.observer import HISTORY, rank_closed, targets
from autosali.okx.wire import Rejected

NAMES = [f"M{i}-USDT-SWAP" for i in range(30)]
END = 300 * HOUR


def rows(symbol, *args):
    return [
        Candle(
            symbol,
            END - (HISTORY - i) * HOUR,
            HOUR,
            D(100),
            D(102),
            D(99),
            D(100 + i % 3),
            D(12 + i),
            True,
        )
        for i in range(HISTORY)
    ]


def test_rank_only_confirmed_and_aligned():
    store = Mock()
    store.read.side_effect = rows
    data = rank_closed(store, NAMES, END)
    assert len(data) == 30 and all(v["side"] == 0 for v in data)
    assert rank_closed(store, NAMES[::-1], END) == data
    store.read.side_effect = lambda *args: rows(*args)[1:]
    with pytest.raises(Rejected):
        rank_closed(store, NAMES, END)


@pytest.mark.parametrize(
    "failure",
    ["announcement", "missing", "duplicate", "old", "offline", "different", "clock", "wrong_set"],
)
def test_unverified_observation_not_current(failure):
    summary = {"公开观察名单": NAMES.copy(), "观察时刻": END, "待复核公告": 0}
    data = {
        "at": END + 10,
        "marketAt": END + 1,
        "marketOnline": True,
        "marks": dict.fromkeys(targets(summary), "1"),
    }
    board = {"closeAt": END, "selectedAt": END, "ranks": [{"symbol": s} for s in NAMES]}
    assert live_ranks(data, summary, board) == board
    if failure == "announcement":
        summary["待复核公告"] = 1
    if failure == "missing":
        data["marks"].pop("BTC-USDT-SWAP")
    if failure == "duplicate":
        summary["公开观察名单"][0] = NAMES[1]
    if failure == "old":
        data["at"] += HOUR
    if failure == "offline":
        data["marketOnline"] = False
    if failure == "different":
        board["selectedAt"] -= 1
    if failure == "clock":
        data["at"] = END - 5
    if failure == "wrong_set":
        board["ranks"][0]["symbol"] = "AMENDED"
    assert not live_ranks(data, summary, board)


def test_public_data_cannot_approve_trading():
    flags = readiness(
        {
            "marketOnline": True,
            "marks": {},
            "accountVerified": False,
            "account": None,
            "board": {"ranks": []},
            "drill": {"complete": True},
        },
        "未接入",
    )
    assert [r["passed"] for r in flags] == [True, True, False, False, True, False, False]


def test_illiquid_contract_cannot_block_scoring_pool():
    from dataclasses import replace

    from autosali.survey import scoreable

    candles = rows(NAMES[0])
    assert scoreable(NAMES[0], candles)
    assert not scoreable(NAMES[0], candles[:-1])
    assert not scoreable(NAMES[0], [replace(c, quote_volume=D(0)) for c in candles])


def test_reviewed_notices_keep_delisted_contracts_out():
    from autosali.okx.reviews import quarantined
    from autosali.survey import notice_review

    entries = [
        ("perpetual-futures-for-initusdt", "perpetual futures for INITUSDT ", 1798452010568),
        ("perpetual-futures-for-flexusdt", "perpetual futures for FLEXUSDT", 1798446608263),
        ("xflex-spot-trading-pairs", "xFLEX spot trading pairs", 1798446605329),
    ]
    rows = [
        {
            "标题": "OKX to delist " + title,
            "链接": "https://www.okx.com/help/okx-to-delist-" + slug,
            "公布时间": at,
        }
        for slug, title, at in entries
    ]
    excluded = {"INIT-USDT-SWAP", "FLEX-USDT-SWAP"}
    assert notice_review(rows, [*excluded, "XFLEX-USDT-SWAP"]) == (excluded, [])
    assert excluded <= quarantined(1798452010568)
    assert "INIT-USDT-SWAP" not in quarantined(1798452010567)
    assert notice_review([dict(rows[0], 标题="changed")], [])[1] == [rows[0]["链接"]]


async def test_observer_retries_recover_without_exposing_network_errors(monkeypatch):
    import asyncio
    from contextlib import nullcontext

    from autosali import observer

    store = Mock()
    monkeypatch.setattr(observer, "database", lambda _: nullcontext(Mock()))
    monkeypatch.setattr(observer, "Lease", lambda *_: nullcontext(Mock()))
    monkeypatch.setattr(observer, "MarketStore", lambda _: store)
    summary = {"公开观察名单": NAMES, "待复核公告": 0}
    results = [
        Rejected("合格产品列表为空"),
        OSError("private"),
        dict(summary, 待复核公告=3),
        summary,
    ]
    monkeypatch.setattr(observer, "survey", Mock(side_effect=results))
    waits = []

    async def wait(duration):
        waits.append(duration)

    async def stop(_dsn, data, seconds):
        assert data == summary
        raise asyncio.CancelledError

    monkeypatch.setattr(observer.asyncio, "sleep", wait)
    monkeypatch.setattr(observer, "cycle", stop)
    with pytest.raises(asyncio.CancelledError):
        await observer.observe("test")
    events = [call.args for call in store.event.call_args_list]
    assert waits == [60, 120, 1800]
    assert [e[1] for e in events] == ["更新名单", "巡检暂停", "巡检暂停", "巡检暂停", "巡检通过"]
    assert "合格产品列表为空" in events[1][2] and "private" not in str(events)
    assert "3 条公告" in events[3][2]
