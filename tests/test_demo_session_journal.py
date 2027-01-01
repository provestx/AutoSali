"""在临时测试库中验证独占、崩溃恢复及事件来源。"""

import pytest

from autosali.demo_session_journal import Journal
from autosali.settings import Rejected
from autosali.store import database

pytestmark = pytest.mark.postgres


def test_demo_session_lock_and_recovery(pg_db):
    conn, dsn, schema = pg_db
    with database(dsn, schema=schema) as other:
        first = Journal(other, "demo-test", fixture=True)
        assert first.acquire() is None
        second = Journal(conn, "demo-test", fixture=True)
        with pytest.raises(Rejected, match="已有"):
            second.acquire()
        with pytest.raises(Rejected, match="已有"):
            Journal(other, "demo-test", fixture=True).acquire()
        with other.transaction(), pytest.raises(Rejected, match="独立"):
            first.record(1, {"pending": True})
        first.record(2, {"pending": True}, {"kind": "session", "source": "okx_demo"})
        (row,) = conn.execute(
            "SELECT payload FROM snapshots WHERE category='demo_events'"
        ).fetchone()
        assert row == {"kind": "session", "sessionId": first.session_id, "source": "fixture"}
        # 模拟进程在提交意图后丢失连接，没有执行 release。
    assert second.acquire() == {"pending": True}
    assert second.session_id != first.session_id
    conn.execute("SELECT pg_advisory_unlock_all()")
    with pytest.raises(Rejected, match="执行权"):
        second.record(3, {"pending": False})
    assert Journal(conn, "demo-other", fixture=True).acquire() is None


@pytest.mark.parametrize("format_name", ["original", "candidate", "current"])
def test_interrupted_pair_finishing_preserves_pending_and_identity(pg_db, format_name):
    from types import SimpleNamespace

    from autosali import demo_fifteen as f
    from autosali.abi.flow_source import SCHEMA
    from autosali.demo_session import DemoSession

    conn, dsn, schema = pg_db
    pin = "e" * 64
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
    with database(dsn, schema=schema) as other:
        first = Journal(other, "isolated", fixture=True)
        first.acquire()
        session = DemoSession(None)
        session._binding = SimpleNamespace(fixture=True, api=None)
        session._state = {
            "finishing": True,
            "pending": {"key": "pending"},
            "holding": None,
            "fifteen": pin,
            "intentRecord": record,
        }
        session._view.update(pairVersion="0.2.2", model=f.MODEL, startedAt=1000)

        def save(at, state, *events):
            if format_name != "current":
                events[-1].pop("pairVersion")
            if format_name == "candidate":
                events[-1]["model"] = "ProvMO 0.2.2"
            first.record(at, state, *events)

        session._journal = SimpleNamespace(record=save)
        session._status(
            "finishing",
            "隔离收尾",
            {
                "kind": "account",
                "equity": "10000",
                "startedAt": 1000,
                "sampledAt": 1010,
                "positions": [],
                "openOrders": 1,
                "stops": 0,
            },
        )
    second = Journal(conn, "isolated", fixture=True)
    state = second.acquire()
    try:
        assert state["finishing"] and state["pending"] == {"key": "pending"}
        restored = second.resume_flat(
            (f.CONTRACT,), f.MODEL, 2000, portfolio=True, pair_record=state["intentRecord"]
        )
        assert restored["model"] == f.MODEL and restored["fifteenDigest"] == pin
        assert second.session_id == first.session_id and restored["baseline"]["equity"] == "10000"
    finally:
        second.release()
