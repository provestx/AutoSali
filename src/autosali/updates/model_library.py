"""单一研究模型指针。不可变副本先写完并复验，最后才提交安装记录或切换选择。"""

import os
from contextlib import suppress

from autosali.abi.contracts import PREDICTION
from autosali.local import exclusive, private
from autosali.strategies.contract import encode, fields, matches

from . import components, simulation, unified
from .data_model import FLEXIBLE, OBSERVATION, OFFLINE
from .model_source import ModelSource
from .payload import decode, read, require, sha, version

OPS = (
    "checkComponents",
    "installComponent",
    "selectComponent",
    "rollbackComponent",
    "withdrawComponent",
)
DAMAGED = "已安装的模型副本损坏，请重新核对并修复"
KEYS = (
    "researchHorizons",
    "modelCatalog",
    "modelPackages",
    "researchModel",
    "priorResearch",
    "simulation",
    "unified",
)


def current(state):
    return (
        state.get("researchModel")
        or state.get("simulation")
        or (unified.PACKAGE if state.get("unified") == unified.PACKAGE else None)
    )


def token(state):
    return sha(encode({key: state.get(key) for key in KEYS}))


def folder(home):
    return private(private(home / "updates") / "components-v1")


def _catalog(home, state, *, recovery=None):
    ref = state.get("modelCatalog")
    if not ref:
        return None
    fields(ref, "digest", "commit")
    matches(ref["digest"], "[0-9a-f]{64}")
    matches(ref["commit"], "[0-9a-f]{40}")
    try:
        raw = read(folder(home) / (ref["digest"] + ".index"), components.LIMIT)
        return components.signed_index(raw, ref["digest"], "model")
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        if recovery is None:
            raise
        return recovery.archived_catalog(ref)


def _entries(home, state):
    index = _catalog(home, state)
    return components.catalog(index, "model") if index else {}


def _cached(home, entry):
    path = folder(home) / (entry["digest"] + ".json")
    return components.verify(read(path, entry["bytes"]), entry, "model")


def _preference(state, key, default):
    prefs = state.get("researchHorizons", {})
    require(type(prefs) is dict and prefs.keys() <= state.get("modelPackages", {}).keys(), DAMAGED)
    return prefs.get(key, default)


def active(home, *, planning=False):
    """采集开始时同时固定模型副本和观察周期。进程内不读取最新偏好。"""
    marker = home / "updates" / "state.json"
    if not os.path.lexists(marker):
        return None
    require(home.is_absolute() and not home.is_symlink() and not marker.parent.is_symlink())
    state = decode(read(marker, 131072))
    require(type(state) is dict, DAMAGED)
    key = state.get("researchModel")
    if key is None:
        return None
    matches(key, "[0-9a-f]{64}")
    packages = state.get("modelPackages")
    require(not state.get("simulation") and type(packages) is dict and key in packages, DAMAGED)
    matches(packages[key], "[0-9a-f]{40}")
    entries = _entries(home, state)
    require(key in entries, DAMAGED)
    from autosali.abi.prediction import Predictor

    selected = _cached(home, entries[key])
    if planning:
        require(isinstance(selected, Predictor), "所选模型不支持完整预测接口")
        return selected
    if isinstance(selected, Predictor):
        return None
    return selected.observing(_preference(state, key, selected.observation))


def _publish(home, name, raw):
    from .manager import atomic

    root = folder(home)
    target = root / name
    if os.path.lexists(target):
        require(not target.is_symlink() and target.is_file(), DAMAGED)
    atomic(target, raw)
    require(read(target, len(raw)) == raw, DAMAGED)
    with suppress(OSError):
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _legacy(home, key):
    # 回退要求两份必要副本均完整，不能只检查指针或 0.2 对照头。
    unified.cached(home)
    if key == simulation.PACKAGE:
        simulation.cached(home)
    else:
        require(key == unified.PACKAGE, DAMAGED)


def report(home, state):
    rows = []
    selected = current(state)
    prior = state.get("priorResearch")
    for key, label, commit, size in (
        (simulation.PACKAGE, "0.2", simulation.COMMIT, simulation.SIZE),
        (unified.PACKAGE, "0.1", unified.COMMIT, unified.SIZE),
    ):
        try:
            _legacy(home, key)
            installed = True
        except (OSError, ValueError):
            installed = False
        rows.append(
            {
                "version": label,
                "digest": key,
                "commit": commit,
                "bytes": size,
                "installed": installed,
                "legacy": True,
                "damaged": selected == key and not installed,
                "horizons": [86400, 180],
            }
        )
    issue = revision = None
    try:
        index = _catalog(home, state)
        revision = index["revision"] if index else None
        entries = components.catalog(index, "model") if index else {}
        packages = state.get("modelPackages", {})
        require(type(packages) is dict and packages.keys() <= entries.keys(), DAMAGED)
        for commit in packages.values():
            matches(commit, "[0-9a-f]{40}")
        for key, entry in entries.items():
            m = entry["manifest"]
            reason = components.reason("model", m)
            damaged = False
            if key in packages and not reason:
                try:
                    model = _cached(home, entry)
                    if m["schema"] != PREDICTION:
                        model.observing(_preference(state, key, model.observation))
                except (OSError, ValueError, TypeError, KeyError, ArithmeticError, RecursionError):
                    damaged = True
            horizons = [] if reason else [h["horizonSeconds"] for h in m["heads"]]
            observation = (
                _preference(state, key, m.get("defaultHorizonSeconds", 180)) if not reason else None
            )
            rows.append(
                {
                    "version": m["version"],
                    "digest": key,
                    "bytes": entry["bytes"],
                    "commit": packages.get(key, state["modelCatalog"]["commit"]),
                    "installed": key in packages and not damaged,
                    "damaged": damaged,
                    "legacy": False,
                    "reason": reason,
                    "schema": m["schema"] if not reason else None,
                    "horizons": horizons,
                    "observationHorizons": []
                    if m.get("schema") == PREDICTION
                    else [h for h in horizons if h in OBSERVATION],
                    "offlineHorizons": horizons
                    if m.get("schema") == PREDICTION
                    else [h for h in horizons if h in OFFLINE],
                    "observation": observation,
                    "runtime": None if reason else m["runtime"],
                    "minProtocol": None if reason else m["minProtocol"],
                    "beforeProtocol": None if reason else m["beforeProtocol"],
                    "lookbacks": [] if reason else [h["lookback"] for h in m["heads"]],
                    "inputs": [] if reason else [h["inputs"] for h in m["heads"]],
                    "outputs": [] if reason else [h["outputs"] for h in m["heads"]],
                }
            )
        require(selected is None or any(x["digest"] == selected for x in rows), DAMAGED)
    except (ValueError, TypeError, KeyError, OSError, RecursionError):
        issue = "本机组件目录异常，已保留历史副本。请核对发布源。"
    rows.sort(key=lambda row: version(row["version"]), reverse=True)
    return {
        "token": token(state),
        "selected": selected,
        "componentSelected": state.get("researchModel"),
        "previous": prior,
        "rows": rows,
        "issue": issue,
        "protocol": components.OBSERVATION_PROTOCOL,
        "capabilities": {
            "observation": sorted(OBSERVATION),
            "offline": sorted(OFFLINE),
            "hourly": [86400],
        },
        "revision": revision,
    }


def execute(manager, request):
    op = request["op"]
    home, state = manager.home, manager.state
    if op == "checkComponents":
        require(set(request) <= {"channel", "op", "confirmed"})
        manager.progress("核对 ProvMO 签名主线、组件目录和读取能力")
        source = ModelSource()
        result = source.component_catalog()
        if result is None:
            require(not state.get("modelCatalog"), components.CHANGED)
            return simulation.check_update(manager)
        ref, index = result
        # 本机目录受损时只能从同一已钉住的摘要恢复，不能借故重置追加历史。
        if state.get("modelCatalog") and state["modelCatalog"].get("digest") == ref["digest"]:
            old = index
        else:
            old = _catalog(home, state, recovery=source)
        entries = components.advance(old, index, "model")
        _publish(home, ref["digest"] + ".index", encode(index))
        count = sum(not components.reason("model", e["manifest"]) for e in entries.values())
        message = f"模型目录第 {index['revision']} 版，{len(entries)} 项中 {count} 项兼容。安装后请单独选择。"
        manager.commit("model", message, modelCatalog=ref)
        return message, None
    choosing = op == "selectComponent" and "horizonSeconds" in request
    fields(
        request,
        "channel",
        "op",
        "confirmed",
        "token",
        "digest",
        *(["horizonSeconds"] if choosing else []),
    )
    require(request["confirmed"] is True and request["token"] == token(state), components.CHANGED)
    key = request["digest"]
    matches(key, "[0-9a-f]{64}")
    if op == "installComponent":
        entries = _entries(home, state)
        require(key in entries, components.CHANGED)
        entry = entries[key]
        components.validate("model", entry["manifest"])
        if key in state.get("modelPackages", {}):
            try:
                _cached(home, entry)
            except (OSError, ValueError, TypeError, KeyError, ArithmeticError, RecursionError):
                pass
            else:
                require(False, "该版本已安装，请另行选择")
        source = ModelSource()
        fresh = source.component_catalog()
        require(fresh and fresh[0] == state["modelCatalog"], components.CHANGED)
        raw = source.component(entry)
        components.verify(raw, entry, "model")
        _publish(home, key + ".json", raw)
        _cached(home, entry)
        installed = {**state.get("modelPackages", {}), key: fresh[0]["commit"]}
        message = "模型已核验并安装，未切换研究模型或模拟策略。"
        manager.commit("model", message, modelPackages=installed)
        return message, None

    if op == "withdrawComponent":
        require(key == state.get("researchModel"), components.CHANGED)
        with exclusive(home, unified.LOCK):
            message = "已停用研究对照，保留完整副本、基础模型和原会话。"
            manager.commit("model", message, researchModel=None, priorResearch=key)
        return message, None
    require(op in ("selectComponent", "rollbackComponent"), components.BAD)
    require(op != "rollbackComponent" or key == state.get("priorResearch"), components.CHANGED)
    with exclusive(home, unified.LOCK):
        before = current(state)
        require(before != key or choosing, components.CHANGED)
        if key in (unified.PACKAGE, simulation.PACKAGE):
            require(not choosing, "历史版本的研究周期不可修改")
            require(state.get("model") in (None, unified.PIN), "请先核对本机 Daily 版本")
            _legacy(home, key)
            values = {
                "unified": unified.PACKAGE,
                "researchModel": None,
                "simulation": key if key == simulation.PACKAGE else None,
            }
        else:
            entries = _entries(home, state)
            require(key in entries and key in state.get("modelPackages", {}), DAMAGED)
            model = _cached(home, entries[key])
            planning = entries[key]["manifest"]["schema"] == PREDICTION
            previous = None if planning else _preference(state, key, model.observation)
            values = {"researchModel": key, "simulation": None}
            if choosing:
                require(entries[key]["manifest"]["schema"] == FLEXIBLE, components.CHANGED)
                selected = model.observing(request["horizonSeconds"]).observation
                require(before != key or selected != previous, components.CHANGED)
                values["researchHorizons"] = {**state.get("researchHorizons", {}), key: selected}
                if before == key:
                    message = f"下次研究采集使用 {selected} 秒。当前采集和模拟策略保持原快照。"
                    manager.commit("model", message, **values)
                    return message, None
            elif not planning:
                model.observing(previous)
        message = "已核验并切换研究模型。已有采集保持原快照，模拟委托权限不变。"
        manager.commit("model", message, **values, priorResearch=before, simulationOffer=None)
    return message, None
