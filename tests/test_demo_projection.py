"""合成场次和费用证据。只读投影回归不连接交易适配器。"""

import os
from decimal import Decimal as D
from time import perf_counter

import pytest
from test_demo_observe import ACCOUNT, REQ, SESSION, SYMBOL, T, insert

from autosali.control import demo_observe, demo_research
from autosali.demo_results import Results
from autosali.settings import Rejected

FORECAST = {
    "kind": "forecast",
    "predictionKind": "fifteen_minute",
    "instId": SYMBOL,
    "decisionId": "d1",
    "targetStart": T,
    "targetEnd": T + 900000,
    "modelDigest": "d" * 64,
    "horizon_seconds": 900,
    "mode": "native",
    "decisionUp": True,
    "probabilityUp": "0.49",
    "expectedReturnBps": "0.5",
    "q05Bps": -5.5,
}
INTENT = {
    **FORECAST,
    "predictionKind": "strategy_intent",
    "intent": {"action": "skip", "symbol": SYMBOL, "target": T, "reason": "direction_or_cost"},
}
LABEL = {
    **{k: v for k, v in FORECAST.items() if k != "mode"},
    "predictionKind": "fifteen_minute_label",
    "actualBps": -3.25,
    "actualUp": False,
    "availableAt": T + 900001,
}


@pytest.mark.postgres
def test_replay_matches_39_live_symbols_and_legacy_rows(pg_db):
    conn = pg_db[0]
    rows = [
        dict(FORECAST, instId=f"C{i}-USDT-SWAP", mode="extrapolated", decisionId=f"C{i}")
        for i in range(39)
    ]
    insert(conn, *rows)
    assert Results.replay(conn, "s1", "fixture").counts["predictedLong"] == 39
    three = {
        "kind": "risk",
        "instId": rows[0]["instId"],
        "targetStart": T,
        "predictionKind": "three_minute",
        "side": "short",
    }
    skip = {"kind": "risk", "instId": SYMBOL, "decisionId": "d1", "costSkipped": True}
    more = [LABEL, INTENT, INTENT, skip, skip, three, dict(three, reused=True), *reversed(rows)]
    insert(conn, *more)
    insert(conn, *rows, sid="unrelated", source="local")
    live = Results("s1", "fixture")
    for event in reversed(rows + more):
        live.record(dict(event, source="fixture"))
    restored = Results.replay(conn, "s1", "fixture")
    assert live.counts == restored.counts
    assert restored.counts["predictedLong"] == 39
    assert restored.counts["predictedShort"] == restored.counts["costSkipped"] == 1
    assert len(restored.intents) == 1
    restored.record(dict(rows[0], decisionUp=False, source="fixture"))
    assert restored.counts["predictedLong"] == 38 and restored.conflicts == 1
    assert not restored.untrusted
    assert Results.replay(conn, "s1", "okx_demo").untrusted


@pytest.mark.postgres
def test_trace_900_forecast_intent_and_label(pg_db):
    conn = pg_db[0]
    signal = {
        "engine": "direction-mean.v1",
        "vote": "0.51",
        "meanThresholdBps": "0.25",
        "meanAfterCostBps": "-12.25",
    }
    insert(conn, FORECAST, dict(INTENT, signalCheck=signal), start=T - 1000)
    query = REQ | {"sessionId": "s1", "decisionId": "d1", "timeline": True}
    events = demo_observe.observe(conn, query, clock=lambda: T)["events"]
    assert len(events) == 2 and "目标期尚未结束" in str(events)
    assert "模型方向分" in str(events) and "-12.25" in str(events)
    missing = demo_observe.observe(conn, query, clock=lambda: T + 900010)["events"]
    assert "尚无匹配的封存标签" in str(missing)
    insert(conn, LABEL, start=T + 900002)
    events = demo_observe.observe(conn, query, clock=lambda: T + 900010)["events"]
    assert len(events) == 3 and all(e["kind"] == "risk" for e in events)
    assert "模型预测" in events[-1]["title"] and "49.00%" in str(events[-1])
    assert "跳过" in events[1]["title"] and "-3.250000" in events[0]["detail"]
    assert all(e["decisionId"] == "d1" for e in events)
    assert "-3.250000" in str(events[-1]["facts"])


@pytest.mark.postgres
def test_history_scan_respects_older_contamination_without_leaking_other_session(
    pg_db, monkeypatch
):
    conn = pg_db[0]
    monkeypatch.setattr(demo_observe, "_CHUNK", 2)
    insert(conn, {**SESSION, "mode": "live", "reason": "sentinel"}, sid="isolated")
    insert(conn, SESSION, ACCOUNT, ACCOUNT)
    insert(conn, SESSION, ACCOUNT, sid="isolated")
    result = demo_observe.observe(conn, REQ | {"sessionId": "s1"})
    assert result["quarantinedSessions"] == 1 and result["sessionId"] == "s1"
    assert "isolated" not in str(result) and "sentinel" not in str(result)
    assert result["sessions"][0]["status"] == "运行中"
    with pytest.raises(Rejected, match="隔离"):
        demo_observe.observe(conn, REQ | {"sessionId": "isolated"})
    # 没有按游标缓存过期的信任状态。前段遭改写，后续读取必须拒绝。
    conn.execute(
        'UPDATE snapshots SET payload=payload || \'{"source":"okx_demo"}\'::jsonb WHERE id=3'
    )
    with pytest.raises(Rejected):
        demo_observe.observe(conn, REQ | {"sessionId": "s1"})


@pytest.mark.postgres
def test_session_read_budget(pg_db):
    """设 AUTOSALI_OBSERVE_BENCH=1 时以审查同规模复跑。普通回归也覆盖两个分段。"""
    conn = pg_db[0]
    full = os.getenv("AUTOSALI_OBSERVE_BENCH") == "1"
    prior = 0
    for n in [10000, 100000, 300000, 800000] if full else [demo_observe._CHUNK + 10]:
        conn.execute(
            """INSERT INTO snapshots(at_ms,category,payload)
            SELECT %s+i,'demo_events',jsonb_build_object('kind','account','source','fixture',
            'sessionId','group'||(i%%5)::text,'equity','10000')
            FROM generate_series(%s::integer,%s::integer) i""",
            (T - 900000, prior + 1, n),
        )
        prior = n
        conn.execute("ANALYZE snapshots")
        start = perf_counter()
        result = demo_observe.observe(conn, REQ | {"sessionId": "group2"}, clock=lambda: T)
        print("合成事件", n, "观察查询毫秒", round((perf_counter() - start) * 1000))
        assert len(result["sessions"]) == 5 and len(result["curve"]) == demo_observe.SAMPLES
        assert result["more"] and len(result["events"]) == demo_observe.PAGE


@pytest.mark.parametrize("transfer", ["500", "-200"])
def test_stress_net_does_not_double_charge_fee_or_count_transfers(transfer):
    ledger = Results("s")
    fill = {
        "kind": "fill",
        "instId": SYMBOL,
        "ordId": "1",
        "side": "buy",
        "fillPx": "100",
        "fillSz": "500",
        "fillPnl": "0",
        "reduceOnly": False,
        "feeCcy": "USDT",
    }
    for key, cost in [("9", "-2"), ("10", "1")]:
        ledger.record(dict(fill, tradeId=key, fillTime=str(T), fee=cost))
    proof = {
        "trades": {SYMBOL: {"9": D(-2), "10": D(1)}},
        "funding": {SYMBOL: [(T + 1, D(-2)), (T + 2, D(1))]},
        "bad": set(),
    }
    pos = {
        "instId": SYMBOL,
        "pos": "1000",
        "fee": "-1",
        "fundingFee": "-1",
        "upl": "100",
        "realizedPnl": "-2",
        "markPx": "100",
    }
    account = {
        "positions": [pos],
        "changeAmount": str(D(transfer) + 99),
        "netTransfers": transfer,
        "tradingFees": "-1",
        "fundingTotal": "-1",
    }
    book = {SYMBOL: {"face": "1"}}
    ledger.reconcile(account, proof, book)
    assert "reconciliationIssue" not in account
    assert D(account["netRealized"]) == -2 and D(account["sessionNet"]) == 98
    assert D(account["exitEstimate"]) == 50 and D(account["exitImpactEstimate"]) == 200
    assert D(account["stressExitNet"]) == -152 and D(account["attributionGap"]) == 1
    assert D(demo_research.positions(account, observed=True)[0]["stressExitNet"]) == -152
    assert "stressExitNet" not in demo_research.totals(account)[0]
    ledger.reconcile(account, proof, {})
    assert D(account["sessionNet"]) == 98 and "stressExitNet" not in account
    assert "面值" in account["reconciliationIssue"]
    ledger.reconcile(account, None, book)
    assert "sessionNet" not in account and "attributionGap" not in account
    assert "currentNet" not in pos and "账单" in account["reconciliationIssue"]
    proof["trades"]["ETH-USDT-SWAP"] = {"99": D(-1)}
    ledger.reconcile(account, proof, book)
    assert "sessionNet" not in account and "未对齐" in account["reconciliationIssue"]
    assert D(pos["sessionNet"]) == 98
