"""北京时间日导出，全为本机测试库合成样本。"""

import hashlib
import json

import pytest
from test_demo_observe import FILL, REQ, SESSION, insert

from autosali.control import demo_observe
from autosali.control.demo_observe import observe
from autosali.market import DAY, HOUR
from autosali.settings import Rejected

pytestmark = pytest.mark.postgres
START = DAY * 20000 - 8 * HOUR
QUERY = REQ | {"dayStart": START, "export": {}}


def test_multi_session_day_pages_anchored_and_redacted(pg_db, monkeypatch):
    db, _, _ = pg_db
    monkeypatch.setattr(demo_observe, "now_ms", lambda: START + DAY + 1)
    insert(db, SESSION, sid="previous", start=START - 1, source="local")
    insert(db, SESSION, sid="next", start=START + DAY, source="local")
    insert(db, SESSION, sid="fixture", start=START)
    for i in range(125):
        insert(
            db,
            SESSION | {"secret": "not-for-export"},
            sid=f"case{i}",
            start=START + i,
            source="local",
        )
    insert(db, FILL, sid="case0", start=START + 100, source="okx_demo")
    insert(db, FILL, sid="case1", start=START + DAY - 1, source="okx_demo")
    insert(db, SESSION, sid="final", start=START + DAY - 1, source="local")
    first = observe(db, QUERY)
    assert not first["sessions"] and not first["events"]
    a = first["export"]
    assert a["recordedCount"] == 128 and a["at"] == START + DAY - 1
    insert(db, SESSION, sid="late", start=START + 1, source="local")
    b = observe(db, QUERY | {"export": {k: a[k] for k in ("through", "before", "at")}})["export"]
    assert b["before"] is None and b["through"] == a["through"]
    assert a["duplicates"] + b["duplicates"] == 1
    for page in (a, b):
        raw = "\n".join(page["lines"]) + "\n"
        assert hashlib.sha256(raw.encode()).hexdigest() == page["sha256"]
        assert "case0" not in raw and "not-for-export" not in raw
    records = [json.loads(line) for line in a["lines"] + b["lines"]]
    assert len({r["eventId"] for r in records}) == len(records) == 127
    assert len({r["sessionId"] for r in records}) == 126
    assert sum(r["kind"] == "fill" for r in records) == 1
    assert all(
        START <= r["recordedAt"] < START + DAY and r["independent"] is False for r in records
    )


def test_current_day_empty_exact_boundary_and_bad_inputs(pg_db, monkeypatch):
    db, _, _ = pg_db
    monkeypatch.setattr(demo_observe, "now_ms", lambda: START + 20)
    assert observe(db, QUERY)["export"] is None
    insert(db, SESSION, SESSION, start=START + 20, source="local")
    page = observe(db, QUERY)["export"]
    assert page["recordedCount"] == 1 and page["at"] == START + 20
    for invalid in (
        {"dayStart": True},
        {"dayStart": START + 1},
        {"dayStart": START + DAY},
        {"sessionId": "s1"},
        {"kind": "risk"},
        {"export": {"at": START + 21, "through": 2, "before": 1}},
    ):
        with pytest.raises(Rejected):
            observe(db, QUERY | invalid)
    insert(db, FILL, FILL | {"fillPx": "99"}, start=START, source="okx_demo")
    with pytest.raises(Rejected):
        observe(db, QUERY)


@pytest.mark.parametrize(
    "extra",
    [
        {"environment": "live"},
        {"mode": "live"},
        {"x-simulated-trading": "0"},
        {"dataSource": "fixture"},
    ],
)
def test_invalid_duplicate_cannot_hide_behind_first_trade(pg_db, extra):
    db, _, _ = pg_db
    insert(db, FILL, FILL | extra, start=START, source="okx_demo")
    with pytest.raises(Rejected):
        observe(db, QUERY)


def test_model_scope_covers_replay_receipts_and_day_export(pg_db):
    from autosali import demo_fifteen

    db, _, _ = pg_db
    scope = {"modelScope": "ProvMO 0.2.2"}
    session = SESSION | {
        "model": scope["modelScope"],
        "horizon_seconds": 900,
        "modelDigest": "a" * 64,
        "experimentSha256": demo_fifteen.CONTRACT,
        "intentDigest": "b" * 64,
        "intentRecordDigest": "c" * 64,
        "intentLimit": 2,
        "startedAt": START,
    }
    insert(db, session, sid="current", start=START, source="local")
    insert(db, FILL, sid="current", start=START + 1, source="okx_demo")
    insert(db, session | {"model": "ProvMO-15M"}, sid="unknown", start=START + 2, source="local")
    insert(db, session | {"model": "ProvMO 0.2.1"}, sid="old", start=START + 3, source="local")
    result = observe(db, REQ | scope)
    assert result["sessionId"] == "current"
    assert [s["id"] for s in result["sessions"]] == ["current"]
    assert result["quarantinedSessions"] == 0
    assert len(observe(db, REQ)["sessions"]) == 3
    for sid in ("old", "unknown"):
        with pytest.raises(Rejected):
            observe(db, REQ | scope | {"sessionId": sid})
    day = observe(db, QUERY | scope)["export"]
    assert day["recordedCount"] == 2
    assert {json.loads(line)["kind"] for line in day["lines"]} == {"session", "fill"}
    assert observe(db, QUERY | {"modelScope": "ProvMO 0.2.3"})["export"] is None


def test_mixed_session_is_not_assigned_to_either_version(pg_db):
    db, _, _ = pg_db
    latest = SESSION | {"model": "ProvMO 0.2.2", "horizon_seconds": 900, "modelDigest": "a" * 64}
    insert(db, latest, latest | {"model": "ProvMO 0.2.1"}, source="local", start=START)
    for version in ("0.2.1", "0.2.2"):
        scope = {"modelScope": "ProvMO " + version}
        assert not observe(db, REQ | scope)["sessions"]
        assert observe(db, QUERY | scope)["export"] is None
    for invalid in ("ProvMO-15M", "0.2.2", None, True):
        with pytest.raises(Rejected):
            observe(db, REQ | {"modelScope": invalid})


def test_protocol_model_is_separate_from_version_and_history_is_accessible(pg_db):
    from autosali import demo_fifteen as f

    db, _, _ = pg_db
    event = SESSION | {
        "model": f.MODEL,
        "horizon_seconds": 900,
        "modelDigest": "a" * 64,
        "experimentSha256": f.CONTRACT,
        "intentDigest": "b" * 64,
        "intentRecordDigest": "c" * 64,
        "intentLimit": 2,
        "startedAt": START,
    }
    insert(db, event, sid="old", start=START, source="local")
    insert(db, event | {"pairVersion": "0.2.3"}, sid="new", start=START + 1, source="local")
    scope = {"modelScope": "ProvMO 0.2.3"}
    assert observe(db, REQ | scope)["sessions"][0]["model"] == "ProvMO 0.2.3"
    assert observe(db, REQ | {"sessionId": "old"})["sessionId"] == "old"
    assert observe(db, QUERY)["export"]["recordedCount"] == 2
    day = observe(db, QUERY | scope)["export"]
    assert day["recordedCount"] == 1
    assert json.loads(day["lines"][0])["pairVersion"] == "0.2.3"


def test_scope_cannot_hide_conflicting_trade_across_sessions(pg_db):
    db, _, _ = pg_db
    current = SESSION | {
        "model": "ProvMO-15M",
        "pairVersion": "0.2.3",
        "modelDigest": "a" * 64,
        "horizon_seconds": 900,
    }
    insert(db, current, sid="new", start=START, source="local")
    insert(db, FILL, sid="new", start=START + 1, source="okx_demo")
    insert(db, FILL | {"fillPx": "99"}, sid="old", start=START + 2, source="okx_demo")
    with pytest.raises(Rejected, match="重复成交记录冲突"):
        observe(db, QUERY | {"modelScope": "ProvMO 0.2.3"})
