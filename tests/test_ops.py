import pytest

from autookx.okx.wire import Rejected, now_ms
from autookx.ops import Lease, observe
from autookx.store import database


@pytest.mark.postgres
def test_failover_watchdog(pg_db):
    _, dsn, schema = pg_db
    scope = "offline-management"
    with (
        database(dsn, schema=schema) as a,
        database(dsn, schema=schema) as b,
        Lease(a, scope) as first,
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
        a.close()
        with pytest.raises(Rejected):
            first.heartbeat()
        with Lease(b, scope) as next_lease:
            assert next_lease.epoch > old
            next_lease.heartbeat()
            assert observe(b, scope, now_ms(), 2000) == "已收到心跳"
            assert b.execute("select state from alerts").fetchone() == ("resolved",)
