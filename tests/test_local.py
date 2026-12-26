import json
import socket
import tempfile
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from autosali import local
from autosali.okx.wire import Rejected


def test_service_lock_and_directory(tmp_path):
    private = local.private(tmp_path / "mine")
    with (
        local.exclusive(private, "lock"),
        pytest.raises(Rejected),
        local.exclusive(private, "lock"),
    ):
        pytest.fail()
    with local.exclusive(private, "lock"):
        pass
    (tmp_path / "link").symlink_to(private)
    with pytest.raises(Rejected):
        local.private(tmp_path / "link")
    private.chmod(0o750)
    with pytest.raises(Rejected):
        local.private(private)


def call(home, op):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(5)
        client.connect(str(home / "control.sock"))
        client.sendall(json.dumps({"op": op}).encode() + b"\n")
        with client.makefile("rb") as f:
            return json.loads(f.readline())


def test_private_postgres_backup_upgrade_and_control(monkeypatch, tmp_path):
    from importlib.util import find_spec

    if not find_spec("pgserver"):
        pytest.skip("需要 Python 3.12 与 local 依赖")
    # macOS 的套接字路径上限很短，不使用 pytest 的长目录名。
    parent = tmp_path if len(bytes(tmp_path)) < 50 else Path.cwd()
    with tempfile.TemporaryDirectory(dir=parent, prefix="pg 试") as folder:
        home = Path(folder)
        with local.cluster(home) as dsn:
            with psycopg.connect(dsn, autocommit=True) as conn:
                assert conn.execute("SHOW listen_addresses").fetchone() == ("",)
                assert conn.execute("SELECT inet_server_addr()").fetchone() == (None,)
                conn.execute("CREATE DATABASE restore_test")
            with local.services(home, dsn, "public", market=False) as procs:
                assert call(home, "drill")["ok"]
                data = call(home, "snapshot")["data"]
                assert data["drill"]["complete"] and not data["orderAccess"]
                assert not data["marketOnline"] and not data["accountRequested"]
            assert all(p.poll() is not None for p in procs)
            assert not local.connected(home)
            archive = local.backup(home, dsn)
            recovered = make_conninfo(dsn, dbname="restore_test")
            local.pg("pg_restore", "--exit-on-error", "--dbname", recovered, archive)
            with psycopg.connect(recovered) as conn:
                assert conn.execute("SELECT COUNT(*) FROM autosali.offline_intents").fetchone() == (
                    4,
                )
        assert not (home / "pg16/postmaster.pid").exists()
        marker = home / "release"
        marker.write_text("0.2.0")
        with local.cluster(home) as dsn, psycopg.connect(dsn) as conn:
            assert conn.execute("SELECT COUNT(*) FROM autosali.offline_intents").fetchone() == (4,)
            assert marker.read_text().strip() == local.VERSION
            assert len(list(archive.parent.glob("*.dump"))) == 2
        monkeypatch.setattr(local, "VERSION", "0.1.0")
        with pytest.raises(Rejected), local.cluster(home):
            pytest.fail()
        assert not (home / "pg16/postmaster.pid").exists()
        assert len(list(archive.parent.glob("*.dump"))) == 2
