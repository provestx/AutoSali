"""更新入口测试。可选的真实私有模型夹具只在仓外，测试不接账户或网络。"""

import json
import os
from contextlib import closing
from pathlib import Path
from typing import ClassVar

import pytest
from test_provmo3m import BTC, clock, rows
from test_provmo_clock import CUT, DAY, issue, mature, seed

from autosali import demo_three as three
from autosali.local import exclusive
from autosali.provmo3m.audit import audit
from autosali.provmo3m.capture import Recorder
from autosali.provmo3m.export import save
from autosali.provmo3m.tape import Tape, database
from autosali.settings import Rejected
from autosali.updates import __main__ as cli
from autosali.updates import simulation as sim
from autosali.updates import unified
from autosali.updates.manager import Manager

CHECK = {"channel": "model", "op": "checkSimulation", "confirmed": False}
APPLY = {"channel": "model", "op": "installSimulation", "confirmed": True, "offer": sim.OFFER}
ROLL = {"channel": "model", "op": "rollbackSimulation", "confirmed": True}
WITHDRAW = {"channel": "model", "op": "withdrawUnified", "confirmed": True}


def test_check_requires_pinned_private_index(tmp_path, monkeypatch):
    class Source:
        ok = False

        def identity(self):
            return self.ok

        def _read(self, host, path, accept, limit):
            assert self.ok and path == f"/contents/{sim.FOLDER}/current.json?ref={sim.COMMIT}"
            return b"{}"

    monkeypatch.setattr(sim, "ModelSource", Source)
    m = Manager(tmp_path, tmp_path)
    for request in (CHECK, APPLY, ROLL, {**CHECK, "url": "file:"}):
        with pytest.raises(Rejected):
            m.execute(request)
    Source.ok = True
    with pytest.raises(Rejected):
        m.execute(CHECK)
    assert not m.index.exists()


@pytest.fixture
def files(monkeypatch):
    if not all(os.environ.get(k) for k in ("TEST_PROVMO_SIMULATION", "TEST_PROVMO_UNIFIED")):
        pytest.skip("私仓版本夹具未配置")
    new = Path(os.environ["TEST_PROVMO_SIMULATION"])
    old = Path(os.environ["TEST_PROVMO_UNIFIED"])

    class Source:
        calls: ClassVar[list[str]] = []
        bad = None

        def identity(self):
            return True

        def _read(self, host, path, accept, limit):
            assert host == sim.API and accept == sim.RAW
            for folder, sub, ver, mod in (
                (new, sim.FOLDER, sim.COMMIT, sim),
                (old, "research/unified/candidate", unified.COMMIT, unified),
            ):
                for name in (mod.NAME, "current.json"):
                    if path == f"/contents/{sub}/{name}?ref={ver}":
                        raw = (folder / name).read_bytes()
                        assert len(raw) <= limit
                        self.calls.append(name)
                        return raw[:-1] + b"!" if self.bad == name else raw
            raise AssertionError("unexpected URL")

    monkeypatch.setattr(sim, "ModelSource", Source)
    monkeypatch.setattr(unified, "ModelSource", Source)
    return Source


def test_cli_from_installed_old_to_new_then_offline_rollback(files, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "directory", lambda: tmp_path)
    monkeypatch.setattr(cli, "check_environment", lambda: None)
    out = []
    monkeypatch.setattr(cli, "emit", lambda **row: out.append(row))

    def request(q):
        assert cli.perform(json.loads(json.dumps(q))) == 0
        result = out[-1]
        assert result["ok"]
        return result

    old = request({"op": "installUnified", "channel": "model", "confirmed": True})
    assert not old["state"].get("model") and old["state"]["unifiedBuild"] == unified.BUILD
    baseline = three.load(tmp_path)
    assert request(CHECK)["offer"] == sim.OFFER
    assert sim.active(tmp_path) is None
    assert request(APPLY)["state"]["simulationBuild"] == sim.BUILD
    assert files.calls.count(unified.NAME) == files.calls.count(sim.NAME) == 1
    assert sim.active(tmp_path)["models"]["A"] == baseline == three.load(tmp_path)
    assert request(CHECK)["state"]["simulationBuild"] == sim.BUILD
    n = len(files.calls)
    assert request(ROLL)["state"]["unifiedBuild"] == unified.BUILD
    assert sim.active(tmp_path) is None and len(files.calls) == n


def test_new_install_damage_session_lock_and_repair(files, tmp_path):
    m = Manager(tmp_path, tmp_path)
    m.execute(CHECK)
    for q in (
        {**APPLY, "confirmed": False},
        {**APPLY, "file": "x"},
        {**APPLY, "offer": {**sim.OFFER, "commit": "a" * 40}},
    ):
        with pytest.raises(Rejected):
            m.execute(q)
    for name in (sim.NAME, "current.json", unified.NAME):
        files.bad = name
        with pytest.raises(Rejected):
            m.execute(APPLY)
        assert not m.state.get("simulation") and unified.state(tmp_path) is None
    files.bad = None
    with exclusive(tmp_path, unified.LOCK), pytest.raises(Rejected):
        m.execute(APPLY)
    assert unified.state(tmp_path) is None
    m.execute(APPLY)
    with exclusive(tmp_path, unified.LOCK), pytest.raises(Rejected):
        m.execute(ROLL)
    with pytest.raises(Rejected):
        m.execute(WITHDRAW)
    (m.space / sim.BUILD / sim.NAME).write_bytes(b"wrong")
    assert m.report()["simulationDamaged"] and m.report()["unifiedBuild"] == unified.BUILD
    with pytest.raises(Rejected):
        sim.active(tmp_path)
    m.execute(CHECK)
    m.execute(APPLY)
    assert m.report()["simulationBuild"] == sim.BUILD
    m.execute(ROLL)
    m.execute(WITHDRAW)
    assert unified.state(tmp_path) == "disabled"


@pytest.mark.parametrize("long", [True, False])
def test_on_time_shadow_and_legacy_replay(files, tmp_path, long, monkeypatch):
    m = Manager(tmp_path, tmp_path)
    m.execute(CHECK)
    m.execute(APPLY)
    current = [CUT - 1]
    old = three.load(tmp_path)
    recorder = Recorder(tmp_path, old)
    recorder.clock_value = {
        "offsetMs": 0,
        "uncertaintyMs": 12,
        "sampledAtMs": CUT - 1000,
        "readyUtcNs": str((CUT - 500) * 1_000_000),
    }
    with closing(database(tmp_path, True)) as db:
        tape = Tape(
            db,
            recorder.books,
            old,
            clock=lambda: current[0],
            monotonic=lambda: clock(current[0])[1],
        )
        tape.shadow = sim.active(tmp_path)
        seed(tape, long=long)
        issue(tape, recorder, current)
        btc, eth = rows(db, "prediction")
        assert btc["instId"] == BTC and "shadow02" not in eth
        output = btc["shadow02"]
        assert output["modelId"] == ("F15-C4" if long else "F15-R")
        assert output["referencePUp"] == btc["pUp"] and not output["executionEnabled"]
        assert not output["signalQualified"] and not btc["trainingEligible"]
        assert rows(db, "candidate_input")[0]["inferencePerformed"] == long
        assert tape.shadow_state == (btc["scheduledAtMs"], output["balanceAfter"])
        mature(tape, current)
        monkeypatch.setattr("autosali.provmo3m.export.now", lambda: current[0] + 100000)
        target = tmp_path / "sample.zip"
        assert save(tmp_path, DAY, target)["clock"]["challengerPairs"] == 1
        assert audit(target, DAY)["clockAudit"]["challengerPairs"] == 1
