from unittest.mock import AsyncMock

import pytest

from autosali.checklist import audit
from autosali.okx.wire import DemoKeys
from autosali.store import database


@pytest.mark.postgres
@pytest.mark.parametrize(
    "case", ["no_keys", "verified", "missing", "discrepancy", "notice", "network"]
)
def test_read_only_checklist(pg_db, case, monkeypatch):
    db, dsn, schema = pg_db
    keys = (
        None if case == "no_keys" else DemoKeys("11", "fake-key", "fake-secret", "fake-passphrase")
    )
    names = [f"X{i}-USDT-SWAP" for i in range(30)]

    def survey(dsn, keys=None):
        return {
            "模拟专户观察名单": names,
            "公开观察名单": names,
            "待复核公告": int(case == "notice"),
        }

    async def watch(dsn, targets, seconds, bars):
        assert "BTC-USDT-SWAP" in targets
        if case == "network":
            raise TimeoutError("never-leak")
        return {
            "行情检查": "已收到全部频道",
            "标记价": dict.fromkeys(targets, "1"),
            "本轮未收到": [],
            "窗口缺口": int(case == "missing"),
            "故障次数": 0,
        }

    check = AsyncMock(return_value={"待核实": case == "discrepancy"})
    monkeypatch.setattr("autosali.checklist.watch", watch)
    monkeypatch.setattr("autosali.checklist.survey", survey)
    monkeypatch.setattr("autosali.checklist.reconcile", check)
    monkeypatch.setattr("autosali.checklist.database", lambda dsn: database(dsn, schema=schema))
    result = audit(dsn, keys=keys, seconds=5)
    assert bool(result["未解决"]) == (case != "verified")
    assert check.called == (keys is not None)
    assert "never-leak" not in str(result) and "fake" not in str(result)
    assert db.execute("select payload from snapshots").fetchone()[0]["下单"] == "禁止"
