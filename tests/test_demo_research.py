"""本地研究数据桥。所有模拟订单与小时线都是独立测试库内的构造记录。"""

import hashlib
import json

import pytest
from psycopg.errors import CheckViolation
from test_demo_observe import ACCOUNT, DECISION, FILL, ORDER, REQ, SESSION, SYMBOL, insert

from autosali.control import demo_observe, demo_research
from autosali.control.demo_observe import observe
from autosali.market import DAY, HOUR
from autosali.settings import Rejected

pytestmark = pytest.mark.postgres
T = DAY * 20000
START = REQ | {"sessionId": "sessionForTests", "export": {}}
PREDICTION = {
    **DECISION,
    "signalAt": T,
    "targetStart": T,
    "targetEnd": T + DAY,
    "inputStart": T - 26 * HOUR,
    "inputEnd": T - 2 * HOUR,
    "inputEndExclusive": T - HOUR,
    "generatedAt": T,
    "model": "ProvMO 0.1",
    "modelDigest": "a" * 64,
    "modelSha256": "b" * 64,
    "inputSha256": "c" * 64,
    "ruleVersion": "v1.0",
    "predictionKind": "prospective",
    "result": "hold",
    "decisionId": "rawDecision",
    "predictionId": "rawPrediction",
}


def write(db, *rows, start=T, source="fixture"):
    insert(db, *rows, sid=START["sessionId"], start=start, source=source)


def export(db, req=START):
    page = observe(db, req)["export"]
    raw = ("\n".join(page["lines"]) + "\n").encode()
    assert hashlib.sha256(raw).hexdigest() == page["sha256"]
    assert page["schema"] == "autosali.provmo.v1"
    return page, [json.loads(s) for s in page["lines"]]


def candles(db, n=24, *, symbol=SYMBOL, kind="trade", close="101", delay=0):
    db.execute(
        """INSERT INTO bars (symbol,kind,interval_ms,start_ms,o,h,l,c,quote_volume,confirmed,received_ms)
           SELECT %s,%s,%s,%s+i::bigint*%s,100,110,90,%s::numeric,1000,true,%s+(i::bigint+1)*%s+%s
           FROM generate_series(0,%s) AS i""",
        (symbol, kind, HOUR, T, HOUR, close, T, HOUR, delay, n - 1),
    )


def test_maturity_requires_full_public_trade_bars_received_by_cutoff(pg_db, monkeypatch):
    db, _, _ = pg_db
    write(db, PREDICTION)
    candles(db, kind="mark")
    candles(db, symbol="ETH-USDT-SWAP")
    candles(db, delay=2)
    for cutoff, status in [(T + DAY - 1, "pending"), (T + DAY, "missing"), (T + DAY + 2, "mature")]:
        monkeypatch.setattr(demo_observe, "now_ms", lambda at=cutoff: at)
        _, rows = export(db)
        assert rows[0]["labelStatus"] == status
        if status != "mature":
            assert len(rows) == 1 and "up" not in rows[0]
    assert rows[1]["kind"] == "market_label" and rows[1]["source"] == "fixture"
    assert (
        rows[1]["labelUp"] is True
        and rows[1]["targetOpen"] == "100"
        and rows[1]["targetClose"] == "101"
    )
    assert (
        rows[1]["predictionId"] == rows[0]["predictionId"] and rows[1]["availableAt"] == T + DAY + 2
    )
    assert rows[0]["predictionKind"] == "historical_replay" and rows[0]["inputSha256"] == "c" * 64
    assert rows[0]["inputEndExclusive"] == T - HOUR and rows[0]["witnessedAt"] is None
    assert rows[1]["matureAt"] is rows[1]["verifiedAt"] is rows[1]["finalizedAt"] is None
    evidence = [
        [T + i * HOUR, "100", "110", "90", "101", "1000", T + (i + 1) * HOUR + 2] for i in range(24)
    ]
    digest = hashlib.sha256(json.dumps(evidence, separators=(",", ":")).encode()).hexdigest()
    assert rows[1]["hours"] == 24 and rows[1]["publicBarsSha256"] == digest
    assert all(row["independent"] is False and row["a13Eligible"] is False for row in rows)
    assert "测试夹具 · 上涨" in str(observe(db, REQ)["decision"])


def test_replay_is_marked_even_with_mature_labels_and_never_treated_as_a_new_forecast(pg_db):
    db, _, _ = pg_db
    write(
        db,
        {**PREDICTION, "result": "research_only", "dataSource": "provmo_holdout24"},
        {
            **PREDICTION,
            "generatedAt": T + 1,
            "model": "fixture",
            "dataSource": demo_research.MARKET,
        },
        source="local",
        start=T + 2 * DAY,
    )
    candles(db, close="100")
    _, rows = export(db)
    assert rows[0]["predictionKind"] == "late" and rows[2]["predictionKind"] == "historical_replay"
    assert rows[1]["source"] == "okx_public_history_candles_1H" and rows[1]["labelUp"] is False


def test_target_gaps_and_invalid_inputs_never_create_labels(pg_db):
    db, _, _ = pg_db
    write(db, PREDICTION, {**PREDICTION, "targetEnd": T + HOUR})
    candles(db, n=23)
    _, rows = export(db)
    assert [r["labelStatus"] for r in rows] == ["unknown", "missing"]
    assert all(r["kind"] == "decision" for r in rows)


def test_a13_only_compares_local_clock_never_grants_independent_status(pg_db):
    db, _, _ = pg_db
    early = {
        **PREDICTION,
        "model": "fixture",
        "dataSource": "fixture",
        "generatedAt": T - 100,
        "independent": True,
        "a13Eligible": True,
        "witnessedAt": T - 50,
        "schema": "provmo-a13-readonly-1",
    }
    write(
        db,
        early,
        {**early, "inputEnd": T - HOUR},
        {**early, "generatedAt": T - 5},
        {**early, "dataSource": "provmo_holdout24"},
        start=T - 10,
    )
    write(db, early, {**early, "generatedAt": T})
    page, rows = export(db)
    assert all(s.isascii() for s in page["lines"])
    assert [r["predictionKind"] for r in rows] == [
        "late",
        "late",
        "historical_replay",
        None,
        None,
        "prospective",
    ]
    assert rows[-1]["recordedUtc"].endswith("23:59:59.990000Z")
    assert rows[-2]["inputEndExclusive"] is None
    for row in rows:
        assert row["independent"] is row["a13Eligible"] is False
        assert row["witnessedAt"] is None and row["schema"] == "autosali.provmo.v1"


def test_a13_local_fee_sign_delay_and_absent_values_never_create_a_paper_event(pg_db):
    db, _, _ = pg_db
    write(
        db,
        {**FILL, "fillTime": T - 5},
        {**FILL, "tradeId": "902", "fee": "0.001", "fillTime": T + 10},
        {**FILL, "tradeId": "903", "fee": None, "fillTime": T},
    )
    _, (missing, rebate, cost) = export(db)
    assert cost["fee"] == "-0.0550" and cost["feeCost"] == "0.0550"
    assert rebate["feeCost"] == "-0.001" and missing["feeCost"] is None
    assert cost["observedDelayMs"] == 5 and rebate["observedDelayMs"] is None
    assert missing["fillUtc"].endswith("00:00:00.000000Z")
    assert all(r["kind"] == "fill" and not r["a13Eligible"] for r in (cost, rebate, missing))


def test_a13_runtime_diagnostics_allow_known_issues_only_and_no_legacy_upgrade(pg_db):
    db, _, _ = pg_db
    issues = ["venue", "independent_witness", "source_manifests", "fixture", "input_window"]
    report = {
        "target": "provmo-a13-readonly-1",
        "eligible": False,
        "independent": False,
        "missingOrIncompatible": issues,
        "other": "notAllowed",
    }
    early = {
        **PREDICTION,
        "model": "fixture",
        "dataSource": "fixture",
        "generatedAt": T - 100,
        "a13": report,
        "inputEndExclusive": None,
    }
    write(db, early, start=T - 10)
    page, (row,) = export(db)
    assert row["a13Issues"] == sorted(issues) and "notAllowed" not in str(page)
    assert row["inputEndExclusive"] is row["predictionKind"] is None
    write(db, {**early, "a13": {**report, "eligible": True}})
    with pytest.raises(Rejected, match="A13"):
        export(db)


def test_early_bar_never_counts_as_confirmed_and_historical_rows_show_labels(pg_db):
    db, _, _ = pg_db
    write(db, {**PREDICTION, "dataSource": "provmo_holdout24"}, {**PREDICTION, "signalAt": T + 1})
    with pytest.raises(CheckViolation):
        candles(db, delay=-1)
    _, rows = export(db)
    assert len(rows) == 2 and rows[1]["predictionKind"] == "historical_replay"
    assert rows[1]["labelStatus"] == "missing"
    candles(db)
    latest, previous = observe(db, REQ)["events"]
    assert "目标期未记录" in str(latest)
    assert "行情收齐" in str(previous) and "测试夹具 · 上涨" in str(previous)


def test_ambiguous_attribution_and_forged_local_receipts_fail_closed(pg_db):
    db, _, _ = pg_db
    write(db, FILL, {**FILL, "decisionId": "different"})
    with pytest.raises(Rejected, match="冲突"):
        export(db)
    insert(db, ACCOUNT, source="local", sid="unverified")
    with pytest.raises(Rejected, match="来源"):
        observe(db, REQ | {"kind": "order"})


def test_identifying_reason_and_unstructured_version_text_are_not_exported(pg_db):
    db, _, _ = pg_db
    write(db, {**PREDICTION, "reason": "账号 一二三四五", "ruleVersion": "unsafeVersion"})
    _, (item,) = export(db)
    assert item["ruleVersion"] is None and "一二三" not in item["reason"]


def test_stable_pseudonyms_and_no_identifiers_credentials_or_private_payload(pg_db):
    db, _, _ = pg_db
    detail = {"decisionId": "rawDecision", "clOrdId": "RawClient", "ordId": "RawOrder"}
    unsafe = {
        "uid": "unsafeUID",
        "secret": "neverInclude",
        "raw": {"key": "neverInclude"},
        "passphrase": "neverInclude",
        "account": "neverInclude",
    }
    write(
        db,
        SESSION,
        {**PREDICTION, **unsafe, "decisionId": "hold1"},
        {**ORDER, "clOrdId": "RawRejected", "ordId": "", "state": "rejected"},
        {**PREDICTION, "result": "intent", "side": "buy", "reason": "测试意图"},
        {**ORDER, **detail, "state": "accepted", "accFillSz": "0"},
        {**FILL, **detail, "tradeId": "RawTrade", "slippageBps": "10000"},
        {**ACCOUNT, "fundingFee": "-0.05", "fees": "-0.055", **unsafe},
        {"kind": "error", "reason": "key=neverInclude", "headers": unsafe},
    )
    insert(db, {**unsafe, "kind": "session"}, category="demo_checkpoint", sid=START["sessionId"])
    page, rows = export(db)
    for word in (
        "rawDecision",
        "rawPrediction",
        "RawClient",
        "RawTrade",
        "RawOrder",
        "unsafeUID",
        "neverInclude",
        "sessionForTests",
        "passphrase",
    ):
        assert word not in str(page)
    assert rows == export(db)[1]
    _, account, fill, order, decision, rejected, hold, _ = rows
    assert account["fundingFee"] == "-0.05" and account["realizedPnl"] is None
    assert account["positions"][0]["net"] == "60"
    assert fill["decisionId"] == order["decisionId"] == decision["decisionId"]
    assert fill["ordId"] == order["ordId"] and fill["clOrdId"] == order["clOrdId"]
    assert fill["fillPx"] == "100.01"
    assert fill["slippageBps"] == "1.00000000" and fill["fee"] == "-0.0550"
    assert order["state"] == "accepted" and order["accFillSz"] is None
    assert rejected["state"] == "rejected" and rejected["accFillSz"] is None
    assert hold["result"] == "hold" and hold["reason"] == DECISION["reason"]
    trace = observe(db, REQ | {"sessionId": START["sessionId"], "decisionId": "rawDecision"})
    assert [e["kind"] for e in trace["events"]] == ["fill", "order", "decision"]
    assert "累计成交" not in trace["events"][1]["detail"]


def test_input_window_digest_and_complete_positive_prices(pg_db):
    db, _, _ = pg_db
    prices = [str(i) for i in range(1, 26)]
    digest = hashlib.sha256(json.dumps(prices, separators=(",", ":")).encode()).hexdigest()
    first = {**PREDICTION, "inputCloses": prices, "inputSha256": digest, "dataSource": "fixture"}
    write(db, first)
    assert export(db)[1][0]["inputCloses"] == prices
    write(db, {**first, "inputCloses": prices[:-1] + ["99"]})
    with pytest.raises(Rejected, match="摘要"):
        export(db)


def test_missing_or_unverified_costs_are_not_zero(pg_db):
    db, _, _ = pg_db
    write(db, {**FILL, "fee": "", "referencePx": "", "fillPnl": None}, {**ACCOUNT, "positions": []})
    _, (account, fill) = export(db)
    assert account["fees"] is account["fundingFee"] is account["realizedPnl"] is None
    assert fill["fee"] is fill["slippageBps"] is fill["fillPnl"] is None


def test_export_pins_time_and_event_sequence_across_pages(pg_db, monkeypatch):
    db, _, _ = pg_db
    write(db, PREDICTION, *([ORDER] * demo_research.EXPORT_PAGE))
    monkeypatch.setattr(demo_observe, "now_ms", lambda: T + DAY - 1)
    page, rows = export(db)
    assert len(rows) == demo_research.EXPORT_PAGE and page["before"]
    candles(db)
    write(db, FILL, start=T + DAY + 2)
    monkeypatch.setattr(demo_observe, "now_ms", lambda: T + DAY + 3)
    cursor = {key: page[key] for key in ("through", "at", "before")}
    page2, rows2 = export(db, START | {"export": cursor})
    assert page2["before"] is None and len(rows2) == 1 and rows2[0]["labelStatus"] == "pending"
    assert page["at"] == page2["at"] and page["through"] == page2["through"]
    assert len({r["eventId"] for r in rows + rows2}) == demo_research.EXPORT_PAGE + 1


@pytest.mark.parametrize(
    "bad",
    [
        {"export": {"path": "/tmp/wrong"}},
        {"export": True},
        {"export": {"through": 1, "before": 2, "at": 1}},
        {"kind": "order"},
        {"decisionId": "t"},
        {"sessionId": None},
        {"before": 10},
    ],
)
def test_export_cannot_accept_a_path_or_filtered_or_unbound_request(pg_db, bad):
    db, _, _ = pg_db
    write(db, SESSION)
    with pytest.raises(Rejected):
        observe(db, START | bad)
