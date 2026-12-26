import asyncio
import json
import stat

import pytest

from autosali.control.practice import SCOPE
from autosali.control.server import Control, directory, serve
from autosali.okx.wire import Rejected
from autosali.ops import Lease

PARAMS = {
    "group": "B2",
    "length": 72,
    "penalty": 10,
    "score": 75,
    "capBps": 20,
    "adds": 0,
    "refresh": 24,
    "confirmations": 1,
}


def act(ctrl, action, ref=None):
    pending = ctrl.handle({"op": "prepare", "action": action, "ref": ref})
    return ctrl.handle({"op": "confirm", "confirmed": True, "token": pending["token"]})


@pytest.mark.postgres
def test_versions_and_offline_protections(pg_db, tmp_path):
    db, _, _ = pg_db
    with Lease(db, SCOPE) as lease:
        ctrl = Control(db, lease, tmp_path, tmp_path)
        ctrl.handle({"op": "save", "params": PARAMS})
        draft = ctrl.handle({"op": "prepare", "action": "publish", "ref": 1})
        ctrl.handle({"op": "save", "params": PARAMS})
        with pytest.raises(Rejected):
            ctrl.handle({"op": "confirm", "confirmed": True, "token": draft["token"]})
        act(ctrl, "exercise")
        act(ctrl, "publish", 1)
        act(ctrl, "rollback", 3)
        x = ctrl.handle({"op": "snapshot"})["data"]
        assert not x["orderAccess"] and not x["accountVerified"]
        assert x["positions"][0]["version"] == 1 and x["versions"][0]["id"] == 4
        assert ctrl.journal.read(SCOPE).version == 3
        assert ctrl.journal.read(SCOPE).limits.max_adds == PARAMS["adds"]
        act(ctrl, "emergency")
        state = ctrl.handle({"op": "snapshot"})["data"]
        assert state["positions"][0]["qty"] == "60" and state["pending"][0]["reduce"]
        act(ctrl, "settle")
        assert not ctrl.handle({"op": "snapshot"})["data"]["positions"]
        for bad in [
            {"score": 75},
            {**PARAMS, "group": "live"},
            {**PARAMS, "adds": True},
            {**PARAMS, "token": "secret"},
        ]:
            with pytest.raises(Rejected):
                ctrl.handle({"op": "save", "params": bad})


@pytest.mark.postgres
def test_one_time_and_expiry(pg_db, tmp_path, monkeypatch):
    db, _, _ = pg_db
    with Lease(db, SCOPE) as lease:
        ctrl = Control(db, lease, tmp_path, tmp_path)
        act(ctrl, "lock")
        token = ctrl.handle({"op": "prepare", "action": "recover"})["token"]
        req = {"op": "confirm", "confirmed": True, "token": token}
        with monkeypatch.context() as m:
            m.setattr("time.monotonic", lambda: 10**15)
            with pytest.raises(Rejected):
                ctrl.handle(req)
        assert ctrl.journal.read(SCOPE).breaker.level == 3
        req["token"] = ctrl.prepare({"action": "recover"})["token"]
        ctrl.handle(req)
        assert ctrl.journal.read(SCOPE).breaker.level == 0
        with pytest.raises(Rejected):
            ctrl.handle(req)
        content = str(db.execute("select changes from offline_journal").fetchall())
        assert req["token"] not in content


def test_control_home(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTOSALI_HOME", str(tmp_path))
    tmp_path.chmod(0o755)
    with pytest.raises(Rejected):
        directory()
    tmp_path.chmod(0o700)
    assert directory() == tmp_path


@pytest.mark.postgres
async def test_unix_socket(pg_db, tmp_path, monkeypatch):
    _, dsn, schema = pg_db
    from autosali.store import database

    monkeypatch.setattr(
        "autosali.control.server.database", lambda dsn: database(dsn, schema=schema)
    )
    monkeypatch.setenv("AUTOSALI_HOME", str(tmp_path))
    path = tmp_path / "control.sock"
    service = asyncio.create_task(serve(dsn, tmp_path, tmp_path))
    try:
        async with asyncio.timeout(3):
            while not path.exists():
                if service.done():
                    service.result()
                await asyncio.sleep(0.01)
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            reader, writer = await asyncio.open_unix_connection(path)
            writer.write(b'{"op":"order","token":"never-leak"}\n')
            await writer.drain()
            reply = await reader.readline()
            assert json.loads(reply)["ok"] is False and b"never-leak" not in reply
            writer.close()
            await writer.wait_closed()
    finally:
        service.cancel()
        await asyncio.gather(service, return_exceptions=True)
    assert not path.exists()
