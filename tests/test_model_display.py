"""只用内存中的模拟记录检查模型展示。"""

from types import SimpleNamespace

from autosali.demo_fifteen import MODEL
from autosali.demo_pair import PairRun
from autosali.demo_session import DemoSession


def test_session_records_real_version_and_projects_only_registered_signals():
    session = DemoSession(None)
    session._binding = SimpleNamespace(fixture=False, api=None)
    events = []
    session._journal = SimpleNamespace(record=lambda at, state, *rows: events.extend(rows))
    session._state = {"pending": None, "holding": None, "fifteen": "a" * 64}
    session._view.update(pairVersion="0.2.2", model=MODEL)
    session._status("running", "测试")
    assert events[-1]["model"] == "ProvMO 0.2.2"
    assert session._view["model"] == MODEL
    legs = [
        {"instId": symbol, "side": side, "targetStart": 1800000000000, "decisionId": key * 32}
        for symbol, side, key in (("BTC-USDT-SWAP", "long", "a"), ("ETH-USDT-SWAP", "short", "b"))
    ]
    session._save(flowPair={"legs": [leg | {"units": "1"} for leg in legs]})
    session._save(flowPair=None)
    assert session._view["pairSignals"] == legs
    assert not session._view["fills"] and not session._view["orders"]


def test_market_progress_separates_real_and_historical_data():
    progress = {"mature": 6, "history": 90, "pool": 100, "ready": 78, "reason": "等待公开行情"}
    progress.update(
        historyPool=100,
        historyReady=95,
        feeReady=72,
        cachedMinutes=12345,
        valuation=True,
        status="tail",
        tailReady=12,
        decisionTarget=300,
        issuedMs=300,
        decisionReason="等待确认",
    )
    run = SimpleNamespace(
        closed=SimpleNamespace(is_set=lambda: False),
        orders=SimpleNamespace(plan=None),
        market=SimpleNamespace(step=lambda journal: progress),
    )
    session = SimpleNamespace(_view={}, _state={})
    PairRun.poll(run, session)
    assert session._view == {
        "pairMature": 6,
        "pairHistory": 90,
        "pairRequired": 96,
        "pairPool": 100,
        "pairReady": 78,
        "pairHistoryPool": 100,
        "pairHistoryReady": 95,
        "pairFeesReady": 72,
        "pairCachedMinutes": 12345,
        "pairValuation": True,
        "pairTailReady": 12,
        "experimentStatus": "等待公开行情 · 等待确认",
    }
