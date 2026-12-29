import time

import pytest

from autosali.okx.wire import Rejected, now_ms
from autosali.ops import Lease, observe
from autosali.store import database


@pytest.mark.postgres
def test_failover_watchdog(pg_db):
    _, dsn, schema = pg_db
    scope = "offline-management"
    with (
        database(dsn, schema=schema) as a,
        database(dsn, schema=schema) as b,
        Lease(a, scope) as first,
    ):
        first.heartbeat()
        with pytest.raises(Rejected), Lease(b, scope):
            pytest.fail()
        assert observe(b, scope, now_ms(), 2000) == "已收到心跳"
        for _ in range(3):
            assert observe(b, scope, now_ms() + 3000, 2000) == "离线待核实"
        assert b.execute("select count(*) from alerts").fetchone() == (1,)
        old = first.epoch
        backend_pid = a.info.backend_pid
        a.close()
        with pytest.raises(Rejected):
            first.heartbeat()
        # 客户端 close 返回时，服务端可能尚未清理旧连接。等原进程的锁真正释放。
        deadline = time.monotonic() + 2
        while b.execute(
            "SELECT 1 FROM pg_locks WHERE pid=%s AND locktype='advisory' AND granted",
            (backend_pid,),
        ).fetchone():
            assert time.monotonic() < deadline, "原演练连接关闭后未释放独占锁"
            time.sleep(0.01)
        with Lease(b, scope) as next_lease:
            assert next_lease.epoch > old
            next_lease.heartbeat()
            assert observe(b, scope, now_ms(), 2000) == "已收到心跳"
            assert b.execute("select state from alerts").fetchone() == ("resolved",)
