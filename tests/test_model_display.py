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
    session._state["intentRecord"] = {
        "pair": {"manifest": "a" * 64, "version": "0.2.2"},
        "entry": {"digest": "b" * 64},
        "limit": 2,
    }
    session._view.update(pairVersion="0.2.2", model=MODEL)
    session._status("running", "测试")
    assert events[-1]["model"] == MODEL and events[-1]["pairVersion"] == "0.2.2"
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


def test_journal_reopens_original_candidate_and_corrected_events():
    from autosali import demo_fifteen as f
    from autosali.abi.flow_source import SCHEMA
    from autosali.demo_session_journal import Journal
    from autosali.strategies.contract import encode, sha

    pin = "c" * 64
    record = {
        "model": pin,
        "startedAt": 1000,
        "limit": 2,
        "entry": {"digest": "b" * 64},
        "options": f.options(f.STRICT, 10),
        "pair": {
            "schema": SCHEMA,
            "manifest": pin,
            "version": "0.2.2",
            "selection": ["d" * 64] * 4,
        },
    }
    session = DemoSession(None)
    session._binding = SimpleNamespace(fixture=False, api=None)
    events = []
    session._journal = SimpleNamespace(record=lambda at, state, *rows: events.extend(rows))
    session._state = {"pending": None, "holding": None, "fifteen": pin, "intentRecord": record}
    session._view.update(pairVersion="0.2.2", model=MODEL, startedAt=1000)
    session._status("paused", "隔离验证")
    row = events[-1]
    assert row["model"] == MODEL and row["intentRecordDigest"] == sha(encode(record))

    def restore(event, snapshot=record):
        journal = SimpleNamespace(
            previous_id="a" * 32,
            fixture=False,
            check=lambda: None,
            conn=SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchone=lambda: (event,))),
            _timeline=lambda *args: {"series": []},
        )
        return Journal.resume_flat(
            journal, (f.CONTRACT,), MODEL, 2000, portfolio=True, pair_record=snapshot
        )

    legacy = {k: v for k, v in row.items() if k != "pairVersion"}
    for state in ("paused", "running", "finishing", "blocked", "recovering"):
        for item in (legacy, row, legacy | {"model": "ProvMO 0.2.2"}):
            restored = restore(item | {"state": state})
            assert restored["model"] == MODEL and restored["fifteenDigest"] == pin
    for bad in (
        {"model": "ProvMO 0.2.3"},
        {"modelDigest": "e" * 64},
        {"pairVersion": "0.2.3"},
        {"source": "fixture"},
        {"intentRecordDigest": None},
        {"experimentSha256": "0" * 64},
    ):
        assert not restore(row | bad)
    assert not restore(legacy | {"model": "ProvMO 0.2.2"}, None)


def test_partial_minutes_without_history_then_current_round_result():
    progress = {
        "mature": 0,
        "pool": 279,
        "ready": 176,
        "warmKnown": False,
        "status": "warm",
        "targetMs": 1800000000000,
        "reason": "正在读取已收盘的分钟行情",
    }
    run = SimpleNamespace(
        closed=SimpleNamespace(is_set=lambda: False),
        orders=SimpleNamespace(plan=None),
        market=SimpleNamespace(step=lambda journal: progress),
    )
    session = SimpleNamespace(_view={}, _state={})
    PairRun.poll(run, session)
    view = session._view
    assert (view["pairReady"], view["pairPool"]) == (176, 279)
    assert not view["pairWarmKnown"] and view["pairHistoryReady"] is None
    assert view["pairCurrentFeesReady"] is None and view["pairRecordedAt"] is None
    progress.update(
        status="issued",
        ready=279,
        currentFeesReady=278,
        tailReady=279,
        issueTarget=progress["targetMs"],
        recorded=progress["targetMs"],
    )
    PairRun.poll(run, session)
    assert view["pairStage"] == "issued" and view["pairCurrentFeesReady"] == 278
    assert view["pairTailReady"] == 279
    assert view["pairRecordedAt"] == view["pairIssuedAt"] == view["nextTargetAt"]
