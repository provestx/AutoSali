"""本地合成包和 Git 对象，唯一替身为 GitHub 传输。不包含正式权重或凭据。"""

import copy
import os
import subprocess
import sys
from dataclasses import asdict, replace
from decimal import Decimal

import pytest
import test_strategy_library as lib

from autosali import demo_three_strategy as execution
from autosali.local import exclusive
from autosali.settings import Rejected
from autosali.strategies import source
from autosali.strategies.contract import FrozenStrategy, encode
from autosali.strategies.parameters import Parameters
from autosali.strategies.portfolio import CURRENT, PREVIOUS, checked_entry
from autosali.updates import __main__ as cli
from autosali.updates import components as protocol
from autosali.updates import model_library, simulation, unified
from autosali.updates.manager import Manager
from autosali.updates.model_source import API, JSON, RAW, ModelSource, _oid
from autosali.updates.payload import decode, sha

RULE = Parameters("balanced-7", "8.7.1", "1.0.0", "2.0.0", 5333, 4667, 3, 77, 35, maxPositions=4)
CHECK = {"channel": "model", "op": "checkComponents", "confirmed": False}


def package(version="8.2.1"):
    manifest = {
        "id": "provmo",
        "version": version,
        "minProtocol": "1.0.0",
        "beforeProtocol": "2.0.0",
        "schema": "provmo.heads.v1",
        "runtime": "linear-ppm.v1",
        "purpose": "research-only",
        "heads": [],
    }
    obj = {"manifest": manifest, "weights": {}, "vectors": {}}
    for h, bar in ((180, 60), (86400, 3600)):
        manifest["heads"].append(
            {
                "horizonSeconds": h,
                "barSeconds": bar,
                "lookback": 4,
                "inputs": ["logReturn.1", "volumeRatio.2", "upFraction.3"],
                "outputs": ["pUp", "returnBps", "direction"],
            }
        )
        obj["weights"][str(h)] = {
            "pUp": [0, 1000000, 0, 0],
            "returnBps": [0, 0, 1000000, 0],
            "direction": [0, 0, 0, 1000000],
        }
        obj["vectors"][str(h)] = {
            "closes": [1, 2, 3, 6],
            "volumes": [10, 20, 30, 50],
            "expected": {"pUp": 666667, "returnBps": 1000000, "direction": 1},
        }
    return obj


def catalog(kind, packages, revision=1):
    index = {"schema": protocol.INDEX, "kind": kind, "revision": revision, "entries": []}
    files = {}
    for obj in packages:
        data = encode(obj)
        key = sha(data)
        files[key + ".json"] = data
        index["entries"].append(
            {"manifest": obj.get("manifest", obj), "digest": key, "bytes": len(data)}
        )
    files["catalog.json"] = encode(index)
    return files, f"{protocol.LABEL[kind]}: {sha(files['catalog.json'])}"


class ModelGit:
    def __init__(self, *models, revision=1):
        self.calls = []
        files, message = catalog("model", models, revision)
        self.files = files
        self.archived = None
        self.tree = {}
        self.blobs = {}
        tree = self.build({"releases": {"components-v1": files}})
        self.record = copy.deepcopy(lib.GitHub().record)
        self.record["name"] = "main"
        self.record["commit"]["sha"] = f"{revision:040x}"
        commit = self.record["commit"]["commit"]
        commit.update(message=message, tree={"sha": tree})

    def build(self, files):
        items, raw = [], bytearray()
        for path, data in sorted(files.items()):
            folder = type(data) is dict
            mode = "040000" if folder else "100644"
            oid = self.build(data) if folder else _oid("blob", data)
            if not folder:
                self.blobs[oid] = data
            raw.extend(f"{mode.lstrip('0')} {path}\0".encode() + bytes.fromhex(oid))
            items.append(
                {
                    "sha": oid,
                    "mode": mode,
                    "type": "tree" if folder else "blob",
                    "path": path,
                    "size": len(data),
                }
            )
        key = _oid("tree", raw)
        self.tree[key] = {"sha": key, "truncated": False, "tree": items}
        return key

    def read(self, host, path, accept, limit, **kwargs):
        assert host == API
        self.calls.append(path)
        if path.startswith("/contents/releases/components-v1/catalog.json?ref="):
            assert accept == RAW and path.endswith(f"?ref={1:040x}")
            raw = self.archived or b"!"
        elif path.startswith("/git/blobs/"):
            assert accept == RAW
            raw = self.blobs[path.split("/")[-1]]
        else:
            assert accept == JSON
            if path == "":
                raw = encode({"id": 1512912257, "full_name": "provestx/ProvMO", "private": True})
            elif path == "/branches/main":
                raw = encode(self.record)
            else:
                assert path.startswith("/git/trees/")
                raw = encode(self.tree[path.split("/")[-1]])
        assert len(raw) <= limit
        return raw

    def attach(self, monkeypatch):
        monkeypatch.setattr(ModelSource, "__init__", lambda self: None)
        monkeypatch.setattr(ModelSource, "_read", self.read)


def command(state, key, op):
    return {
        "channel": "model",
        "op": op + "Component",
        "confirmed": True,
        "token": state["components"]["token"],
        "digest": key,
    }


def test_model_entry_points_and_rollback(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "directory", lambda: tmp_path)
    events = []
    monkeypatch.setattr(cli, "emit", lambda **event: events.append(event))

    def send(request, ok=True):
        assert cli.perform(decode(encode(request))) == int(not ok)
        assert events[-1]["ok"] is ok
        return events[-1]["state"]

    one, two = package(), package("9.0.0")
    git = ModelGit(one)
    git.attach(monkeypatch)
    state = send(CHECK)
    assert sum(path.startswith("/git/blobs/") for path in git.calls) == 1
    a, b = sha(encode(one)), sha(encode(two))
    assert state["components"]["rows"][0]["digest"] == a
    q = command(state, a, "install")
    send({**q, "confirmed": False}, False)
    send({**q, "url": "file:///elsewhere"}, False)
    state = send(q)
    assert model_library.active(tmp_path) is None
    send(q, False)
    state = send(command(state, a, "select"))
    frozen = model_library.active(tmp_path)
    for h in (180, 86400):
        result = frozen.score(h, [1, 3, 4, 4], [1, 2, 2, 2])
        assert result["outputs"] == {"pUp": 500000, "returnBps": 0, "direction": 1}
        assert not result["executionEnabled"]
    for change in (ModelGit(two, revision=2), ModelGit(two), ModelGit(one, two)):
        change.attach(monkeypatch)
        send(CHECK, False)
    ModelGit(one, two, revision=2).attach(monkeypatch)
    state = send(CHECK)
    state = send(command(state, b, "install"))
    assert model_library.active(tmp_path) == frozen
    with exclusive(tmp_path, unified.LOCK):
        send(command(state, b, "select"), False)
    state = send(command(state, b, "select"))
    assert model_library.active(tmp_path).digest == b and frozen.digest == a
    monkeypatch.setattr(ModelSource, "_read", lambda *a: pytest.fail("回退访问了网络"))
    state = send(command(state, a, "rollback"))
    assert model_library.active(tmp_path) == frozen and state["components"]["previous"] == b
    assert Manager(tmp_path, tmp_path).report()["components"] == state["components"]
    (model_library.folder(tmp_path) / (b + ".json")).write_bytes(b"broken")
    state = send(command(state, b, "rollback"), False)
    assert state["components"]["rows"][0]["damaged"] and model_library.active(tmp_path) == frozen


@pytest.mark.parametrize(
    "fault",
    ["signature", "repository", "duplicate", "tree", "blob", "pointer", "symlink", "changed"],
)
def test_model_rejects_replacement(tmp_path, monkeypatch, fault):
    one = package()
    git = ModelGit(one)
    git.attach(monkeypatch)
    manager = Manager(tmp_path, tmp_path)
    manager.execute(CHECK)
    key = sha(encode(one))
    request = command(manager.report(), key, "install")
    signed = git.record["commit"]["commit"]
    if fault == "signature":
        signed["verification"]["verified"] = False
    if fault == "repository":
        git.record["commit"]["author"]["id"] = 123
    if fault == "duplicate":
        signed["message"] += "\n" + signed["message"]
    if fault == "tree":
        git.tree[signed["tree"]["sha"]]["tree"][0]["mode"] = "120000"
    if fault == "blob":
        git.blobs[_oid("blob", encode(one))] = b"!"
    if fault == "pointer":
        signed["message"] = ""
    if fault == "symlink":
        (model_library.folder(tmp_path) / (key + ".json")).symlink_to(manager.index)
    if fault == "changed":
        git.record["commit"]["sha"] = "7" * 40
    before = manager.index.read_bytes()
    with pytest.raises(Rejected):
        manager.execute(request)
    assert manager.index.read_bytes() == before


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"runtime": "python"}, "运行时"),
        ({"minProtocol": "1.1.0"}, "协议"),
        ({"beforeProtocol": "1.0.0"}, "范围"),
        ({"purpose": "execute"}, "研究"),
        ({"command": "x"}, "字段"),
        ({"inputs": ["future.1"]}, "特征"),
        ({"outputs": ["pUp", "submitOrder"]}, "输出"),
        ({"horizonSeconds": 900}, "时效"),
    ],
)
def test_incompatible_is_visible_but_never_downloaded(tmp_path, monkeypatch, change, reason):
    obj = package("9.0.0")
    m = obj["manifest"]
    target = m["heads"][0] if next(iter(change)) in ("inputs", "outputs", "horizonSeconds") else m
    target.update(change)
    git = ModelGit(package(), obj)
    git.attach(monkeypatch)
    manager = Manager(tmp_path, tmp_path)
    manager.execute(CHECK)
    status = manager.report()
    row, ok = status["components"]["rows"][:2]
    assert reason in row["reason"] and not ok["reason"]
    calls = len(git.calls)
    with pytest.raises(Rejected):
        manager.execute(command(status, row["digest"], "install"))
    assert len(git.calls) == calls


@pytest.mark.parametrize(
    "fault", ["weight", "vector", "code", "heads", "noncanonical", "bytes", "nan"]
)
def test_model_rejects_invalid_pure_data(fault):
    obj = package()
    if fault == "weight":
        obj["weights"]["180"]["pUp"].append(True)
    if fault == "vector":
        obj["vectors"]["86400"]["expected"]["pUp"] = 1
    if fault == "code":
        obj["script"] = "denied"
    if fault == "heads":
        obj["manifest"]["heads"] *= 2
    if fault == "nan":
        obj["weights"]["180"]["pUp"][0] = 1.25
    raw = encode(obj) + (b" " if fault == "noncanonical" else b"")
    entry = {
        "manifest": obj["manifest"],
        "digest": sha(raw),
        "bytes": len(raw) + int(fault == "bytes"),
    }
    with pytest.raises(Rejected):
        protocol.verify(raw, entry, "model")


def retained_strategy_history(revision):
    from autosali.strategies.portfolio import EXIT_PRESETS, FIVE_PRESETS, PRESETS

    git = lib.GitHub()
    commit = f"{revision + 4:040x}"
    git.record["commit"]["sha"] = commit
    git.files = {}
    history, pins = [], []
    for n, subset in enumerate((lib.RULES, PRESETS, FIVE_PRESETS, EXIT_PRESETS), 1):
        history.extend(subset)
        index = {
            "schema": f"autosali.strategies.v{n}",
            "revision": n,
            "entries": [r.entry() for r in history],
        }
        url = source._base(commit, multi=n == 2, five=n == 3, exits=n == 4)
        git.files[url + "/manifest.json"] = encode(index)
        for rule in history:
            git.files[f"{url}/{rule.id}/{rule.version}.json"] = encode(asdict(rule))
        label = "" if n == 1 else f"-V{n}"
        pins.append(f"AutoSali-Strategies{label}-SHA256: {sha(encode(index))}")
    git.record["commit"]["commit"]["message"] = "\n".join(pins)
    return git


def strategy_git(monkeypatch, *rules, revision=1):
    git = retained_strategy_history(revision if rules else 0)
    if rules:
        files, message = catalog("strategy", [asdict(rule) for rule in rules], revision)
        git.record["commit"]["commit"]["message"] += "\n" + message
        for name, data in files.items():
            git.files[source._component_url(git.record["commit"]["sha"], name[:-5])] = data
    monkeypatch.setattr(source.httpx, "stream", git.stream)
    return git


def test_strategy_new_parameters_and_previous_auth(tmp_path, monkeypatch):
    strategy_git(monkeypatch)
    library = lib.StrategyLibrary(tmp_path)
    state = library.execute({"op": "check"})
    for old in (PREVIOUS[1], CURRENT[1]):
        state = library.execute(lib.action("install", state, old))
        state = library.execute(lib.action("select", state, old))
    path = tmp_path / "strategies/library-0.6.json"
    before = path.read_bytes()
    prior = library.freeze(identity=FrozenStrategy(CURRENT[1], 3).identity, **lib.GATE)
    incompatible = replace(RULE, version="8.8.0", risk="other")
    strategy_git(monkeypatch, RULE, incompatible)
    state = library.execute({"op": "check"})
    assert len(state["rows"]) == 9 and "风控" in state["unsupported"][0]["reason"]
    assert state["selected"] == prior.rule.digest and state["previous"] == PREVIOUS[1].digest
    with pytest.raises(Rejected):
        library.execute(lib.action("install", state, incompatible))
    state = library.execute(lib.action("install", state, RULE))
    assert state["selected"] == prior.rule.digest
    identity = FrozenStrategy(RULE, 4).identity
    with pytest.raises(Rejected):
        library.freeze(identity=identity, **lib.GATE)
    state = library.execute(lib.action("select", state, RULE))
    with pytest.raises(Rejected):
        library.freeze(identity=identity, **{**lib.GATE, "risk_verified": False})
    with pytest.raises(Rejected):
        library.freeze(identity={**identity, "strategyLimit": 5}, **lib.GATE)
    frozen = library.freeze(identity=identity, **lib.GATE)
    assert prior.rule == CURRENT[1] and frozen.rule == checked_entry(RULE.entry())
    assert frozen.compare(Decimal(".5333"), Decimal(4))[0] == "long"
    assert (
        execution.exit_signal(frozen, Decimal(1), Decimal(100), Decimal("99.65")) == "strategy_stop"
    )
    record = dict(execution.frozen_fields(frozen), experimentSha256=execution.PARAMETERS)
    assert execution.from_fields(record) == frozen
    for bad in (
        {"strategySha256": prior.rule.digest},
        {"strategyCap": 5},
        {"strategyProtocol": "x"},
        {"experimentSha256": execution.EXITS},
    ):
        with pytest.raises(Rejected):
            execution.from_fields({**record, **bad})
    newer = replace(RULE, version="8.9.0", longProbBps=5350, shortProbBps=4650)
    strategy_git(monkeypatch, RULE, incompatible, newer, revision=2)
    state = library.execute({"op": "check"})
    assert next(x for x in state["rows"] if x["digest"] == RULE.digest)["newerAvailable"]
    state = library.execute(lib.action("install", state, newer))
    state = library.execute(lib.action("select", state, newer))
    assert frozen.rule == RULE and library.execute({"op": "status"}) == state
    monkeypatch.setattr(source, "check", lambda: pytest.fail("回退访问了网络"))
    state = library.execute(lib.action("rollback", state, RULE))
    assert state["selected"] == RULE.digest and path.read_bytes() == before
    state = library.execute(lib.action("select", state, CURRENT[1]))
    assert lib.StrategyLibrary(tmp_path).execute({"op": "status"})["selected"] == CURRENT[1].digest
    saved = {"startedAt": 1, "strategy": identity, "entry": RULE.entry()}
    resume = dict(lib.GATE, view=dict(lib.VIEW, startedAt=1, threeMinute=True))
    assert library.freeze(identity=identity, resume_record=saved, **resume) == frozen
    for bad in (None, newer.entry()):
        with pytest.raises(Rejected):
            library.freeze(identity=identity, resume_record={**saved, "entry": bad}, **resume)


@pytest.mark.parametrize(
    "override",
    [
        {"engine": "arbitrary"},
        {"maxPositions": 6},
        {"maxPositions": True},
        {"minProtocol": "2.0.0"},
        {"beforeProtocol": "1.0.0"},
        {"modelCapability": "live"},
        {"stopLossBps": 61},
        {"comparisonBps": 0},
        {"floorBps": -1},
        {"risk": "unchecked"},
        {"takeProfitBps": 0},
        {"longProbBps": 5000},
        {"horizonSeconds": 86400},
        {"version": "bad"},
        {"id": "../x"},
        {"schema": "autosali.strategy.v4"},
    ],
)
def test_strategy_rejects_bad_parameters(override):
    bad = replace(RULE, **override)
    with pytest.raises(Rejected):
        checked_entry(bad.entry())
    with pytest.raises(Rejected):
        FrozenStrategy(bad, 1)


def test_parameters_require_unique_signature_and_immutable_history(tmp_path, monkeypatch):
    git = strategy_git(monkeypatch, RULE)
    library = lib.StrategyLibrary(tmp_path)
    state = library.execute({"op": "check"})
    git.files[source._component_url(git.record["commit"]["sha"], RULE.digest)] += b" "
    # 内存响应会触发长度或摘要拒绝。
    with pytest.raises(Rejected):
        library.execute(lib.action("install", state, RULE))
    git.record["commit"]["commit"]["message"] += "\n" + protocol.LABEL["strategy"] + ": " + "0" * 64
    with pytest.raises(Rejected):
        library.execute({"op": "check"})
    strategy_git(monkeypatch, replace(RULE, stopLossBps=50), revision=2)
    with pytest.raises(Rejected):
        library.execute({"op": "check"})
    strategy_git(monkeypatch)
    with pytest.raises(Rejected):
        library.execute({"op": "check"})
    assert library.execute({"op": "status"}) == state


@pytest.mark.parametrize("kind", ["strategy", "model"])
def test_publisher_builds_only_pinned_data(tmp_path, kind):
    def generate(name, obj, *args):
        path = tmp_path / (name + ".json")
        path.write_bytes(encode(obj))
        directory = tmp_path / name
        tool = [sys.executable, "-IB", "scripts/component_catalog.py", kind, directory, path, *args]
        output = subprocess.check_output(tool, text=True)
        data = (directory / "catalog.json").read_bytes()
        index = protocol.signed_index(data, protocol.pin(output, kind), kind)
        return directory, index

    one = asdict(RULE) if kind == "strategy" else package()
    two = asdict(replace(RULE, version="8.7.2")) if kind == "strategy" else package("9.0.0")
    old, first = generate("one", one)
    with pytest.raises(subprocess.CalledProcessError):
        generate("untrusted", two, "--previous", old, "--previous-sha256", "0" * 64)
    new, index = generate("two", two, "--previous", old, "--previous-sha256", sha(encode(first)))
    assert index["revision"] == 2 and len(index["entries"]) == 2
    for entry in index["entries"]:
        protocol.verify((new / (entry["digest"] + ".json")).read_bytes(), entry, kind)


def test_atomic_failure_before_pointer_switch(tmp_path, monkeypatch):
    from autosali.updates import manager as core

    one = package()
    ModelGit(one).attach(monkeypatch)
    m = Manager(tmp_path, tmp_path)
    m.execute(CHECK)
    request = command(m.report(), sha(encode(one)), "install")
    before = m.index.read_bytes()
    original = core.atomic

    def fail(path, data):
        if path == m.index:
            raise OSError("disk")
        original(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(core, "atomic", fail)
        with pytest.raises(OSError):
            m.execute(request)
    assert m.index.read_bytes() == before and not m.report()["components"]["rows"][0]["installed"]
    Manager(tmp_path, tmp_path).execute(request)


@pytest.mark.skipif(
    not os.environ.get("TEST_PROVMO_SIMULATION") or not os.environ.get("TEST_PROVMO_UNIFIED"),
    reason="需要仓外冻结模型",
)
def test_from_private_components_to_synthetic_and_back(tmp_path, monkeypatch):
    from pathlib import Path

    from autosali.updates import manager as core

    for variable, libname, folder in (
        ("TEST_PROVMO_UNIFIED", unified, "unified"),
        ("TEST_PROVMO_SIMULATION", simulation, simulation.BUILD),
    ):
        dest = tmp_path / "updates" / folder
        dest.mkdir(mode=0o700, parents=True)
        for name in (libname.NAME, "current.json"):
            core.atomic(dest / name, (Path(os.environ[variable]) / name).read_bytes())
    m = Manager(tmp_path, tmp_path)
    m.commit("model", "旧版", unified=unified.PACKAGE, simulation=simulation.PACKAGE)
    assert m.report()["simulationBuild"] == simulation.BUILD
    data = package()
    key = sha(encode(data))
    ModelGit(data).attach(monkeypatch)
    m.execute(CHECK)
    for op in ("install", "select"):
        m.execute(command(m.report(), key, op))
    assert model_library.active(tmp_path).digest == key
    assert m.report()["unifiedBuild"] == unified.BUILD and simulation.active(tmp_path) is None
    monkeypatch.setattr(ModelSource, "_read", lambda *a: pytest.fail("回退访问了网络"))
    m.execute(command(m.report(), simulation.PACKAGE, "rollback"))
    assert simulation.active(tmp_path) and model_library.active(tmp_path) is None
    m.execute(command(m.report(), unified.PACKAGE, "select"))
    assert m.report()["unifiedBuild"] == unified.BUILD and not simulation.active(tmp_path)


def snapshot():
    data = package()
    files, _ = catalog("model", [data])
    entry = decode(files["catalog.json"])["entries"][0]
    return protocol.verify(encode(data), entry, "model")


def test_hourly_shadow_uses_only_checked_closes_and_keeps_legacy_result(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import test_demo_experiment as sample

    from autosali import demo_assessment
    from autosali import demo_experiment as xp

    now = sample.AT + 100
    t = xp.shadow_target(now)

    def base(home, req, clock):
        _, _, digest = xp._shadow_inputs(req, now)
        return {"p": 0.39, "t": t, "key": xp.shadow_key(t), "request": digest, "generated": now}

    monkeypatch.setattr(xp, "_run", base)
    api = SimpleNamespace(
        evaluation_mark=lambda: (now, "100"),
        account_clock=lambda: now,
        experiment_hours=lambda t, shadow: (sample.hours(t)[::-1], now),
    )
    journal = SimpleNamespace(fixture=True, forecast=lambda key, shadow: None)
    account = SimpleNamespace(flat=lambda: True, balance=SimpleNamespace(available=1))

    def assess(model):
        return demo_assessment.evaluate(
            api,
            journal,
            tmp_path,
            account,
            now,
            pending=False,
            holding=False,
            plan=None,
            active=lambda: True,
            research_model=model,
        )

    point, row = assess(snapshot())
    shadow = row.pop("componentShadow")
    assert shadow["horizonSeconds"] == 86400 and shadow["outputs"]["pUp"] == 500000
    assert not shadow["executionEnabled"] and not shadow["trainingEligible"]
    assert point["probabilityUp"] == "0.39" and (point, row) == assess(None)


@pytest.mark.parametrize("limit", range(1, 6))
def test_parameter_budget_never_reverts_to_one_slot(limit):
    from types import SimpleNamespace

    from autosali.okx.demo import DemoAPI

    plan = replace(RULE, maxPositions=limit, id="other-family")
    for slots in range(1, limit + 1):
        obj = SimpleNamespace(_strategy=FrozenStrategy(plan, slots))
        assert DemoAPI._risk_slots(obj) == slots
    with pytest.raises(Rejected):
        FrozenStrategy(plan, limit + 1)


def test_controller_binds_new_identity_but_does_not_start_a_session():
    from threading import Event
    from types import SimpleNamespace

    from autosali import demo_three
    from autosali.control.demo import DemoController

    # 不创建后台任务或连接，仅读取命令边界的待处理对象。
    actor = SimpleNamespace(
        revision="e" * 32,
        closed=False,
        task=SimpleNamespace(done=lambda: False),
        snapshot=lambda: lib.VIEW,
        busy=None,
        connected=True,
        _official=DemoController._official,
        cancelled=Event(),
        wake=Event(),
        pending=None,
    )
    request = dict(
        op="demoThree",
        model=demo_three.MODEL,
        revision=actor.revision,
        confirmed=True,
        contract=execution.PARAMETERS,
        **FrozenStrategy(RULE, 3).identity,
    )
    for change in [
        {"strategyProtocol": "wrong"},
        {"strategyLimit": 6},
        {"confirmed": False},
        {"contract": execution.EXITS},
        {"strategyVersion": "bad"},
        {"risk": "bypass"},
    ]:
        with pytest.raises(Rejected):
            DemoController.accept(actor, {**request, **change})
    assert actor.pending is None and not actor.wake.is_set()
    DemoController.accept(actor, request)
    assert actor.pending[1][0] == FrozenStrategy(RULE, 3).identity


def test_corrupt_catalog_repair_reject_downgrade_and_withdraw(tmp_path, monkeypatch):
    data = package()
    key = sha(encode(data))
    git = ModelGit(data)
    git.attach(monkeypatch)
    m = Manager(tmp_path, tmp_path)
    m.execute(CHECK)
    for op in ("install", "select"):
        m.execute(command(m.report(), key, op))
    with pytest.raises(Rejected):
        m.execute(command(m.report(), key, "install"))
    index = model_library.folder(tmp_path) / (m.state["modelCatalog"]["digest"] + ".index")
    index.write_bytes(b"!")
    assert m.report()["components"]["issue"]
    ModelGit(package("9.1.1"), revision=2).attach(monkeypatch)
    with pytest.raises(Rejected):
        m.execute(CHECK)
    git.attach(monkeypatch)
    m.execute(CHECK)
    assert model_library.active(tmp_path) == snapshot()
    (index.parent / (key + ".json")).write_bytes(b"!")
    assert m.report()["components"]["rows"][0]["damaged"]
    m.execute(command(m.report(), key, "install"))
    assert model_library.active(tmp_path) == snapshot()
    m.execute(command(m.report(), key, "withdraw"))
    assert model_library.active(tmp_path) is None
    m.execute(command(m.report(), key, "rollback"))
    assert model_library.active(tmp_path) == snapshot()


def test_interrupted_strategy_write_does_not_change_selection(tmp_path, monkeypatch):
    strategy_git(monkeypatch, RULE)
    library = lib.StrategyLibrary(tmp_path)
    state = library.execute({"op": "check"})
    state = library.execute(lib.action("install", state, RULE))
    with monkeypatch.context() as patch:

        def fail(*args):
            raise OSError("中断")

        patch.setattr(os, "replace", fail)
        with pytest.raises(OSError):
            library.execute(lib.action("select", state, RULE))
    assert lib.StrategyLibrary(tmp_path).execute({"op": "status"}) == state
    assert not list((tmp_path / "strategies").glob("*.pending"))


def extended_package():
    """第二次发布模拟不同输入、运行时、输出，使用人工可复算的常数和跳变。"""
    obj = package("9.0.0")
    obj["manifest"]["runtime"] = "standardized-linear-ppm.v1"
    minute, daily = obj["manifest"]["heads"]
    minute.update(
        lookback=61, inputs=["simpleReturn.60", "ethReturn.30"], outputs=["pUp", "direction"]
    )
    obj["weights"]["180"] = {
        "centerPpm": [1000000, 0],
        "scalePpm": [1000000, 1000000],
        "pUp": [0, 1000000, -1000000],
        "direction": [0, 0, 1000000],
    }
    obj["vectors"]["180"] = {
        "closes": [1] * 60 + [3],
        "volumes": [1] * 61,
        "ethCloses": [1] * 30 + [2],
        "expected": {"pUp": 500000, "direction": 1},
    }
    daily.update(
        lookback=25, inputs=["simpleRms.24", "rangePosition.24", "rms.24"], outputs=["pUp"]
    )
    obj["weights"]["86400"] = {
        "centerPpm": [0, 0, 0],
        "scalePpm": [100, 200, 300],
        "pUp": [0, 1000000, -1000000, 1000000],
    }
    obj["vectors"]["86400"] = {
        "closes": [1] * 25,
        "volumes": [10] * 25,
        "expected": {"pUp": 500000},
    }
    return obj


def extended_snapshot():
    obj = extended_package()
    files, _ = catalog("model", [obj])
    return protocol.verify(encode(obj), decode(files["catalog.json"])["entries"][0], "model")


def test_extended_model_requires_reference_and_trims_to_clock():
    model = extended_snapshot()
    with pytest.raises(Rejected):
        model.score(180, [1] * 61, [1] * 61)
    with pytest.raises(Rejected):
        model.score(180, [1] * 60, [1] * 60, eth_closes=[1] * 31)
    result = model.score(180, [1] * 60 + [3], [1] * 61, eth_closes=[1] * 31)
    assert result["outputs"] == {"pUp": 731059, "direction": 0}
    assert model.score(86400, [5] * 25, [2] * 25)["outputs"] == {"pUp": 500000}


@pytest.mark.parametrize("fault", ["eth", "mean", "scale", "reference", "future"])
def test_reject_invalid_extension(fault):
    obj = extended_package()
    if fault == "eth":
        del obj["vectors"]["180"]["ethCloses"]
    if fault == "mean":
        obj["weights"]["180"]["centerPpm"].pop()
    if fault == "scale":
        obj["weights"]["180"]["scalePpm"][1] = 0
    if fault == "reference":
        obj["manifest"]["heads"][1]["inputs"][1] = "ethReturn.3"
    if fault == "future":
        obj["manifest"]["heads"][0]["inputs"][1] = "ethReturn.31"
    files, _ = catalog("model", [obj])
    with pytest.raises(Rejected):
        protocol.verify(encode(obj), decode(files["catalog.json"])["entries"][0], "model")


def test_corrupt_local_index_recovers_only_by_original_commit_and_digest(tmp_path, monkeypatch):
    one = package()
    old = ModelGit(one)
    old.attach(monkeypatch)
    manager = Manager(tmp_path, tmp_path)
    manager.execute(CHECK)
    key = sha(encode(one))
    for op in ("install", "select"):
        manager.execute(command(manager.report(), key, op))
    previous = manager.state["modelCatalog"]
    (model_library.folder(tmp_path) / (previous["digest"] + ".index")).write_bytes(b"!")
    new = ModelGit(one, extended_package(), revision=2)
    new.attach(monkeypatch)
    new.archived = new.files["catalog.json"]
    with pytest.raises(Rejected):
        manager.execute(CHECK)
    assert manager.state["modelCatalog"] == previous
    new.archived = old.files["catalog.json"]
    manager.execute(CHECK)
    assert (
        manager.report()["components"]["revision"] == 2
        and model_library.active(tmp_path) == snapshot()
    )


def test_parameters_survive_app_version_without_widening_legacy(tmp_path, monkeypatch):
    from autosali.strategies import library as storage
    from autosali.strategies import portfolio

    strategy_git(monkeypatch, RULE)
    library = lib.StrategyLibrary(tmp_path)
    state = library.execute({"op": "check"})
    state = library.execute(lib.action("install", state, RULE))
    state = library.execute(lib.action("select", state, RULE))
    monkeypatch.setattr(storage, "APP", "1.5.0")
    monkeypatch.setattr(portfolio, "APP", "1.5.0")
    state = library.execute({"op": "status"})
    by_digest = {row["digest"]: row for row in state["rows"]}
    assert by_digest[RULE.digest]["compatible"]
    assert not any(by_digest[r.digest]["compatible"] for r in (*CURRENT, *PREVIOUS))
    assert library.freeze(identity=FrozenStrategy(RULE, 2).identity, **lib.GATE).rule == RULE
    with pytest.raises(Rejected):
        library.execute(lib.action("install", state, CURRENT[1]))


def multi_package(version="9.1.0", periods=(900, 180, 86400, 300, 1800), *, intercept=0):
    """独立合成数据，声明集合和顺序均可变。"""
    seed = package(version)
    manifest = dict(
        seed["manifest"],
        schema="provmo.heads.v2",
        minProtocol="1.1.0",
        defaultHorizonSeconds=900,
        heads=[],
    )
    obj = {"manifest": manifest, "weights": {}, "vectors": {}}
    for seconds in periods:
        source = 86400 if seconds == 86400 else 180
        spec = copy.deepcopy(seed["manifest"]["heads"][int(source == 86400)])
        manifest["heads"].append(dict(spec, horizonSeconds=seconds))
        for k in ("weights", "vectors"):
            obj[k][str(seconds)] = copy.deepcopy(seed[k][str(source)])
    obj["weights"]["900"]["returnBps"][0] = intercept
    obj["vectors"]["900"]["expected"]["returnBps"] += intercept
    return obj
