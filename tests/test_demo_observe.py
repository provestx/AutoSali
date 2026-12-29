"""只在专用测试库写虚拟夹具，不读取私有账户或访问网络。"""

import json

import pytest
from psycopg.types.json import Jsonb

from autosali.control.demo_observe import PAGE, SAMPLES, observe
from autosali.settings import Rejected

T = 1_740_000_000_000
SYMBOL = "BTC-USDT-SWAP"
REQ = {"op": "demoObserve"}
SESSION = {"kind": "session", "state": "running", "model": "ProvMO 0.1"}
DECISION = {
    "kind": "decision",
    "instId": SYMBOL,
    "signalAt": T - 400,
    "probabilityUp": "0.5342",
    "reason": "未突破前 24 小时高点",
    "referencePx": "100",
    "side": "hold",
}
ORDER = {
    "kind": "order",
    "instId": SYMBOL,
    "clOrdId": "demo01",
    "ordId": "101",
    "sz": "100",
    "side": "buy",
    "state": "accepted",
}
FILL = {
    "kind": "fill",
    "instId": SYMBOL,
    "clOrdId": "demo01",
    "ordId": "101",
    "tradeId": "901",
    "fillTime": str(T + 1),
    "side": "buy",
    "fillSz": "60",
    "fillPx": "100.01",
    "fee": "-0.0550",
    "feeCcy": "USDT",
    "fillPnl": "0",
    "referencePx": "100",
}
ACCOUNT = {
    "kind": "account",
    "equity": "989.090000000000000001",
    "available": "700.02",
    "upl": "-10",
    "positions": [{"instId": SYMBOL, "pos": "60", "avgPx": "100.01", "markPx": "99", "upl": "-10"}],
}


def insert(db, *rows, sid="s1", source="fixture", category="demo_events", start=T):
    with db.cursor() as cur:
        cur.executemany(
            "INSERT INTO snapshots (category,at_ms,payload) VALUES (%s,%s,%s)",
            [
                (category, start + i, Jsonb({"sessionId": sid, "source": source, **row}))
                for i, row in enumerate(rows)
            ],
        )


@pytest.mark.parametrize(
    "extra",
    [
        {"kind": "all"},
        {"before": True, "sessionId": "s1"},
        {"before": 5},
        {"sessionId": "../a"},
        {"sessionId": None},
        {"op": "demoStart"},
        {"account": "123"},
        {"mode": "live"},
        {"before": 2**64},
    ],
)
def test_rejects_unknown_or_unsafe_arguments_before_database(extra):
    with pytest.raises(Rejected):
        observe(None, REQ | extra)


@pytest.mark.postgres
def test_empty_no_synthetic_returns_or_legacy_fallback(pg_db):
    db, _, _ = pg_db
    for category in ("demo_checkpoint", "小时观察", "发单演练"):
        insert(db, ORDER, FILL, ACCOUNT, category=category)
    view = observe(db, REQ)
    assert view["sessionId"] is view["positions"] is view["decision"] is None
    assert view["events"] == view["curve"] == view["sessions"] == []
    assert not view["more"]
    with pytest.raises(Rejected):
        observe(db, REQ | {"sessionId": "s1"})


@pytest.mark.postgres
def test_separate_sessions_sanitized_and_no_invented_fill_or_position(pg_db):
    db, _, _ = pg_db
    insert(db, SESSION, DECISION, ACCOUNT, FILL)
    insert(
        db,
        SESSION,
        DECISION,
        {**ORDER, "source": "okx_demo"},
        {**ORDER, "source": "okx_demo", "state": "canceled", "accFillSz": "0"},
        {"kind": "error", "reason": "token=sentinel", "account": "sentinel"},
        sid="s2",
        source="local",
        start=T + 20,
    )
    view = observe(db, REQ)
    encoded = json.dumps(view, ensure_ascii=False)
    assert "sentinel" not in encoded and "989.09" not in encoded
    assert view["sessionId"] == "s2" and view["sessions"][0]["source"] == "okx_demo"
    assert (
        view["decision"]["source"] == "local" and view["decision"]["detail"] == DECISION["reason"]
    )
    assert "53.42%" in encoded and view["positions"] is None and not view["curve"]
    assert "已受理，成交待核实" in encoded and "已撤销，零成交" in encoded
    assert not observe(db, REQ | {"kind": "fill"})["events"]
    risk = observe(db, REQ | {"kind": "risk"})["events"]
    assert len(risk) == 1 and risk[0]["title"] == "运行异常"
    old = observe(db, REQ | {"sessionId": "s1", "kind": "fill"})
    assert old["positions"][0]["net"] == "60" and old["curve"][0]["equity"] == ACCOUNT["equity"]
    assert [e["source"] for e in old["events"]] == ["fixture"]
    assert db.execute("select count(*) from snapshots").fetchone() == (9,)


@pytest.mark.postgres
def test_fills_deduplication_pagination_and_cost_provenance(pg_db):
    db, _, _ = pg_db
    partial = {**ORDER, "state": "canceled", "accFillSz": "60"}
    sell = {**FILL, "side": "sell", "tradeId": "902", "fee": "0.02", "fillPnl": "3"}
    insert(db, SESSION, ORDER, partial, FILL, sell, *([DECISION] * PAGE), FILL)
    view = observe(db, REQ)
    assert view["more"] and len(view["events"]) == PAGE
    page = observe(db, REQ | {"sessionId": "s1", "before": view["events"][-1]["id"]})
    assert not page["more"] and page["events"][2]["title"] == "部分成交，余单撤销"
    fills = observe(db, REQ | {"kind": "fill"})["events"]
    assert [e["tradeId"] for e in fills] == ["902", "901"]
    assert fills[1]["originAt"] == T + 1 and fills[1]["at"] == T + 3
    assert "+1.00 基点" in str(fills[1]) and "-0.0550 USDT" in str(fills[1])
    assert "-1.00 基点" in str(fills[0]) and "0.02 USDT" in str(fills[0])
    assert "3 USDT · 未扣费" in str(fills[0])
    insert(db, {**FILL, "fillPx": "101"})
    with pytest.raises(Rejected, match="冲突"):
        observe(db, REQ | {"kind": "fill"})


@pytest.mark.postgres
def test_absent_costs_and_latest_snapshot_do_not_inherit_old_values(pg_db):
    db, _, _ = pg_db
    insert(
        db,
        SESSION,
        ACCOUNT,
        {"kind": "account", "positions": []},
        {**FILL, "feeCcy": "BTC", "fillPnl": "", "referencePx": ""},
    )
    view = observe(db, REQ)
    assert view["positions"] == [] and view["positionsAt"] == T + 2
    assert view["curve"][-1]["equity"] is None and view["curve"][-1]["upl"] is None
    assert "未计算" in str(view["events"][0]) and "-0.0550" not in str(view)
    insert(db, {"kind": "account"}, start=T + 5)
    assert observe(db, REQ)["positions"] is None


@pytest.mark.postgres
def test_history_is_bounded_and_same_millisecond_uses_latest(pg_db):
    db, _, _ = pg_db
    insert(db, *([ACCOUNT] * (SAMPLES + 3)))
    insert(db, {**ACCOUNT, "equity": "1001"}, start=T + SAMPLES + 2)
    curve = observe(db, REQ)["curve"]
    assert len(curve) == SAMPLES and curve[0]["at"] == T + 3
    assert curve[-1]["equity"] == "1001"


@pytest.mark.postgres
@pytest.mark.parametrize(
    "bad",
    [
        {"source": "live"},
        {"source": "okx_demo"},
        {"mode": "live"},
        {"x-simulated-trading": "0"},
        {"source": None},
        {"fillSz": "0"},
        {"tradeId": "0"},
        {"fillPx": "NaN"},
    ],
)
def test_mixed_sources_or_bad_fill_fail_closed(pg_db, bad):
    db, _, _ = pg_db
    insert(db, SESSION, {**FILL, **bad})
    with pytest.raises(Rejected):
        observe(db, REQ)


@pytest.mark.postgres
def test_trade_timeline_old_short_cycles_and_gaps(pg_db):
    """复现旧版每单三条委托事件和一条成交，所有时间、价格、数量及编号均为合成。"""
    db = pg_db[0]
    insert(db, SESSION)
    for i, symbol in enumerate([SYMBOL, "DOGE-USDT-SWAP"]):
        at = T + 180000 * i + 1000
        decision = f"decision{i}"
        signal = {
            "kind": "risk",
            "predictionKind": "three_minute",
            "instId": symbol,
            "scanAt": at,
            "decisionId": decision,
            "generatedAt": at + 52,
            "targetEnd": at + 180000,
            "side": "short",
            "comparisonSide": "flat",
            "probabilityUp": "0.47",
            "expectedReturnBps": "-0.7",
            "reason": "本批候选待复核。",
        }
        scan = {
            "kind": "risk",
            "predictionKind": "three_scan",
            "scanAt": at,
            "scanStatus": "progress",
            "scanTotal": 80,
            "scanEligible": 46,
            "scanQuoteExcluded": 20,
            "scanPredicted": 1,
            "scanVisited": 46,
            "scanRemaining": 0,
            "scanReused": 0,
            "scanRefused": 0,
            "scanGaps": {"zero_volume": 45},
        }
        gaps = [
            {
                "kind": "risk",
                "predictionKind": "three_minute_gap",
                "gapReason": "zero_volume",
                "scanAt": at,
                "instId": f"SIM{x}-USDT-SWAP",
            }
            for x in range(45)
        ]
        insert(db, scan, *gaps, signal, dict(scan, scanDone=at + 110), start=at + 110)
        for close in (0, 1):
            sent = at + 500 + close * 153000
            common = {
                "decisionId": decision,
                "side": "buy" if close else "sell",
                "instId": symbol,
                "ordId": str(580 + i * 10 + close),
                "clOrdId": f"test{i}{close}",
            }
            order = {**ORDER, **common, "reduceOnly": bool(close), "sz": "60"}
            fill = {**FILL, **common, "tradeId": str(900 + close + i * 10), "fillTime": sent + 3}
            insert(
                db,
                dict(order, state="intent", ordId=""),
                order,
                dict(order, state="filled", accFillSz="60", updatedAt=sent + 3),
                fill,
                fill,
                start=sent + 3000,
            )
        insert(db, *([{"kind": "error", "reason": "账单未核实"}] * 45), start=at + 170000)
    query = REQ | {"timeline": True}
    view = observe(db, query)
    events = view["events"]
    assert not view["more"] and len(events) == 20
    assert [e["at"] for e in events] == sorted([e["at"] for e in events], reverse=True)
    assert sum(e["kind"] == "order" for e in events) == 12
    fills = [e for e in events if e["kind"] == "fill"]
    assert [e["title"] for e in fills] == ["买入平空 · 逐笔成交", "卖出开空 · 逐笔成交"] * 2
    assert all(e["at"] - e["originAt"] == 3000 for e in fills)
    assert "SIM44" in str(events) and "零成交量" in str(events)
    assert "规格排除 14" in str(events) and "已核实 1 币" in str(events)
    assert "本机提交', 'value': '未知" in str(events)
    trace = observe(db, query | {"sessionId": "s1", "decisionId": "decision1"})["events"]
    assert len(trace) == 9 and all(e["symbol"] == "DOGE-USDT-SWAP" for e in trace)
    assert "47.00%" in str(trace) and "-0.7" in str(trace)
    assert not db.execute(
        "SELECT 1 FROM snapshots WHERE payload->>'kind'='fill' AND payload ? 'reduceOnly'"
    ).fetchall()


@pytest.mark.postgres
def test_trade_timeline_unlinked_fill_and_pagination(pg_db):
    db = pg_db[0]
    insert(db, SESSION, dict(ORDER, reduceOnly=False, decisionId="d1"), dict(FILL, decisionId="d2"))
    insert(db, *([DECISION] * PAGE), start=T + 10)
    insert(db, dict(ORDER, state="rejected", reduceOnly=True, reason="风控未通过。"), start=T + 5)
    q = REQ | {"timeline": True, "sessionId": "s1"}
    page = observe(db, q)
    assert page["more"]
    rest = observe(db, q | {"before": page["events"][-1]["id"]})["events"]
    assert len(rest) == 3 and rest[0]["title"].startswith("买入平空")
    assert "开平未知" in rest[1]["title"] and "风控未通过" in rest[0]["detail"]
    for override in ({"timeline": "true"}, {"kind": "order"}, {"export": {}}):
        with pytest.raises(Rejected):
            observe(db, q | override)


@pytest.mark.postgres
@pytest.mark.parametrize(
    "bad",
    [
        {"mode": "extrapolated"},
        {"horizon_seconds": 180},
        {"source": "okx_demo"},
        {"environment": "live"},
        {"mode": "live"},
        {"modelDigest": None},
    ],
)
def test_forecast_must_be_local_and_match_symbol(pg_db, bad):
    db = pg_db[0]
    row = {
        "kind": "forecast",
        "predictionKind": "fifteen_minute",
        "mode": "native",
        "instId": SYMBOL,
        "modelDigest": "a" * 64,
        "horizon_seconds": 900,
    }
    insert(db, SESSION, row, source="local")
    assert observe(db, REQ)["sessions"]
    insert(db, row | bad, source="local")
    with pytest.raises(Rejected):
        observe(db, REQ)
