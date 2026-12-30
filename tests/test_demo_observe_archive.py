"""隔离测试库中的历史场次。显式编号不受选择器容量限制，仍逐段核实来源。"""

import json

import pytest
from test_demo_observe import ACCOUNT, FILL, ORDER, REQ, SESSION, T, insert

from autosali.control import demo_observe as view
from autosali.settings import Rejected

pytestmark = pytest.mark.postgres
OLD = REQ | {"sessionId": "old"}


def bury(db):
    db.execute(
        """INSERT INTO snapshots(category,at_ms,payload)
        SELECT 'demo_events',%s+i,jsonb_build_object('source','fixture','kind','account',
         'sessionId','new'||(i%%120)::text,'equity','1')
        FROM generate_series(1,%s) i""",
        (T + 1000, view._CHUNK + 120),
    )


def test_explicit_old_session_retains_curve_and_export_cursor(pg_db):
    db = pg_db[0]
    insert(db, SESSION, *[ACCOUNT] * 125, sid="old")
    bury(db)
    recent = view.observe(db, REQ)
    assert len(recent["sessions"]) == 100 and "old" not in {s["id"] for s in recent["sessions"]}
    archived = view.observe(db, OLD)
    assert len(archived["sessions"]) == 100 and archived["sessions"][-1]["id"] == "old"
    assert archived["sessions"][:99] == recent["sessions"][:99]
    assert len(archived["curve"]) == 125 and archived["more"]
    first = view.observe(db, OLD | {"export": {}})["export"]
    assert first["recordedCount"] == 126
    insert(db, SESSION, sid="old", start=T + 99999)
    cursor = {k: first[k] for k in ("at", "through", "before")}
    second = view.observe(db, OLD | {"export": cursor})["export"]
    assert second["before"] is None
    assert len({json.loads(line)["eventId"] for line in first["lines"] + second["lines"]}) == 126


def test_archived_session_checks_earlier_source_even_when_hidden(pg_db):
    db = pg_db[0]
    insert(db, SESSION | {"environment": "live"}, sid="old")
    bury(db)
    insert(db, ACCOUNT, sid="old", start=T + 50000)
    bury(db)
    for request in (OLD, OLD | {"export": {}}):
        with pytest.raises(Rejected, match="来源"):
            view.observe(db, request)
    assert view.observe(db, REQ)["sessionId"].startswith("new")


def test_archived_prestart_trade_dedup_and_replayed_order(pg_db):
    db = pg_db[0]
    fill = FILL | {"decisionId": "trace"}
    order = ORDER | {"decisionId": "trace", "reduceOnly": True}
    insert(
        db, fill, SESSION | {"startedAt": T + 1}, order, fill, fill | {"tradeId": "991"}, sid="old"
    )
    bury(db)
    p = view.observe(db, OLD | {"export": {}})["export"]
    rows = [json.loads(line) for line in p["lines"]]
    assert p["recordedCount"] == len(rows) == 3
    assert [r["reduceOnly"] for r in rows if r["kind"] == "fill"] == [True]
    assert view.observe(db, OLD | {"timeline": True})["events"]


def test_archived_timeline_groups_only_its_own_scan(pg_db):
    db = pg_db[0]
    scan = {"kind": "risk", "predictionKind": "three_scan", "scanAt": T, "scanStatus": "quote"}
    insert(db, scan | {"scanSymbols": ["BTC-USDT-SWAP"]}, sid="old")
    insert(db, scan | {"scanSymbols": ["ETH-USDT-SWAP"]}, sid="other")
    insert(db, scan | {"scanSymbols": ["SOL-USDT-SWAP"]}, sid="old", start=T + 100)
    bury(db)
    events = view.observe(db, OLD | {"timeline": True})["events"]
    assert len(events) == 1 and "BTC、SOL" in str(events) and "ETH" not in str(events)
