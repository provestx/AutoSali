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
