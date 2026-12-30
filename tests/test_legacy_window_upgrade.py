"""无界面升级前的停服和最后检查点核查，独立测试库、合成会话。"""

from contextlib import nullcontext
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest
from psycopg.types.json import Jsonb

from autosali.settings import Rejected

ROOT = Path(__file__).resolve().parents[1]
spec = spec_from_file_location("upgrade069", ROOT / "scripts/upgrade069.py")
upgrade = module_from_spec(spec)
spec.loader.exec_module(upgrade)


@pytest.mark.parametrize("path", ["control.sock", "pg16/postmaster.pid"])
def test_original_process_or_stale_marker_blocks_install(tmp_path, path):
    flag = tmp_path / path
    flag.parent.mkdir(exist_ok=True)
    flag.touch()
    with pytest.raises(Rejected, match="原后台"):
        upgrade.offline(tmp_path)
    assert flag.exists()


@pytest.mark.postgres
@pytest.mark.parametrize(
    "status,fields",
    [
        ("running", {}),
        ("paused", {}),
        ("ended", {"hasPosition": True}),
        ("ended", {"book": {"A": 1}}),
        ("ended", {"pending": True}),
        ("ended", {"openOrders": 1}),
        ("ended", {"reviewRequired": True}),
        ("ended", {"finishing": True}),
        ("ended", {}),
    ],
)
def test_legacy_no_window_requires_closed_session_and_flat_checkpoint(
    pg_db, tmp_path, monkeypatch, status, fields
):
    db, dsn, schema = pg_db
    monkeypatch.setattr(upgrade, "local_database", lambda path, stopped: nullcontext(dsn))

    def in_schema(conn):
        assert conn.read_only
        assert schema.startswith("autosali_test_")
        conn.execute(f"SET search_path TO {schema},pg_temp")

    monkeypatch.setattr(upgrade, "select_path", in_schema)
    statement = "INSERT INTO snapshots(at_ms,category,payload) VALUES (1,%s,%s)"
    sid = "a" * 32
    db.execute(
        statement,
        (
            upgrade.CHECKPOINT,
            Jsonb(
                {
                    "sessionId": sid,
                    "version": 1,
                    "fixture": False,
                    "account": "b" * 64,
                    "state": fields,
                }
            ),
        ),
    )
    db.execute(
        statement,
        (
            upgrade.EVENTS,
            Jsonb({"sessionId": sid, "kind": "session", "source": "local", "state": status}),
        ),
    )
    if status == "ended" and not fields:
        upgrade.offline(tmp_path)
    else:
        with pytest.raises(Rejected, match="场次"):
            upgrade.offline(tmp_path)


def test_legacy_window_distinguishes_empty_residue_from_mixed_horizons():
    module = spec_from_file_location("reopen069", ROOT / "scripts/reopen069.py")
    bridge = module_from_spec(module)
    module.loader.exec_module(bridge)
    assert not bridge.needs_compat({"horizonSeconds": 900})
    assert not bridge.needs_compat({"threePoints": [{"source": "fixture"}]})
    empty = {
        "horizonSeconds": 900,
        "threePoints": [],
        "scanRows": [],
        "scanWaiting": [],
        "publicFilters": {},
    }
    assert bridge.needs_compat(empty)
    for key, value in (
        ("threePoints", [{}]),
        ("threeScan", {}),
        ("scanWaiting", ["BTC-USDT-SWAP"]),
        ("nextThreeAt", 1),
        ("publicFilters", {"x": "y"}),
    ):
        with pytest.raises(bridge.Refused):
            bridge.needs_compat({**empty, key: value})
