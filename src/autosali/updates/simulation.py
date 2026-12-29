"""ProvMO 0.2 专用更新器。模型包是只读数据，0.1 仍独立校验、独立运行。"""

import json
import os

from autosali import demo_three as three
from autosali.local import exclusive, private

from . import unified
from .model_source import API, RAW, ModelSource
from .payload import MODEL_FILES, PIN, decode, read, require, sha, trusted, unpack

COMMIT = "6e289ce753629c92565921b6b6b716d588017e35"
INDEX = "6a68dfca086a382403366b4e15276c802744f5515f05dfcac30a8d8b58cf5680"
PACKAGE = "f917d34358383a2bdccafed1f10309293d62f85a44b7a9ccdf6d63dd7b2fee17"
MANIFEST = "e85ec24b43b7b812f85bdfbe1acdbab12eddfbef71d0a89a30c5bbc4f3a569ae"
MODEL = "668d13cd5a9b8bc1edf93d502ff9fd6fffc1136899ef31dbddec9a7f4e847371"
WEIGHTS = "e176500c41b5aaf4c773a9cbd3751f6403344527210695a33a8f70c54cfd53e8"
BUILD = "0.2-simulation-r1"
NAME = "ProvMO-0.2-simulation-r1.zip"
SIZE = 428842
FOLDER = "releases/simulation/0.2-r1"
OFFER = {
    "version": "0.2",
    "commit": COMMIT,
    "digest": PACKAGE,
    "bytes": SIZE,
    "manifestSha256": MANIFEST,
    "modelSha256": MODEL,
}


def inspect(index):
    trusted(index, INDEX)
    data = decode(index)
    require(
        data["schema"] == "provmo.simulation.index.v1"
        and data["version"] == "0.2"
        and data["product"] == "ProvMO"
        and data["channel"] == "simulation"
        and data["build"] == BUILD
        and data["revision"] == 1
        and data["filename"] == NAME
        and data["bytes"] == SIZE
        and data["sha256"] == PACKAGE
        and data["manifest_sha256"] == MANIFEST
        and data["execution_enabled"] is False
        and data["live_enabled"] is False
        and data["rollback"]
        == {"commit": unified.COMMIT, "index_sha256": unified.INDEX, "sha256": unified.PACKAGE}
    )
    return data


def verify(index, raw):
    info = inspect(index)
    require(len(raw) == SIZE)
    trusted(raw, PACKAGE)
    files = unpack(raw)
    require(set(files) == MODEL_FILES | {"manifest.json"})
    trusted(files["manifest.json"], MANIFEST)
    meta = decode(files["manifest.json"])
    require(
        meta["schema"] == "provmo.simulation.v1"
        and meta["heads"] == info["heads"]
        and meta["execution_enabled"] is False
        and meta["live_enabled"] is False
        and meta["build"] == BUILD
        and meta["channel"] == "simulation"
    )
    for k in MODEL_FILES:
        require(meta["members"][k] == {"sha256": sha(files[k]), "bytes": len(files[k])})
    trusted(files["model.json"], MODEL)
    models = decode(files["model.json"])
    require(set(models) == {"daily", "3m", "c4"})
    for head, pin, opts in (
        ("daily", unified.WEIGHTS, {"separators": (",", ":")}),
        ("3m", three.WEIGHTS, {"indent": 2}),
        ("c4", WEIGHTS, {"indent": 2}),
    ):
        require(meta["heads"][head]["model_sha256"] == pin)
        trusted(
            (
                json.dumps(
                    models[head], sort_keys=True, ensure_ascii=False, allow_nan=False, **opts
                )
                + "\n"
            ).encode(),
            pin,
        )
    task = models["c4"]
    require(
        task["models"]["A"] == models["3m"]
        and task["execution_enabled"] is False
        and task["symbol"] == "BTC-USDT-SWAP"
        and task["secondary"] == "ETH-USDT-SWAP"
        and task["horizon_seconds"] == 180
        and task["lag_seconds"] == 60
        and task["cost_gate_bps"] == 10
        and task["legacy_sha256"] == three.WEIGHTS
    )
    unified._vectors(models, decode(files["inputs.json"])["daily"]["features_by_id"])
    from autosali.provmo3m.shadow import self_check

    self_check(task)
    return task


def cached(home):
    folder = home / "updates" / BUILD
    require(not folder.is_symlink() and not folder.parent.is_symlink())
    return verify(read(folder / "current.json", 4096), read(folder / NAME, SIZE))


def active(home):
    pin = unified.state(home)
    marker = home / "updates" / "state.json"
    if not os.path.lexists(marker):
        return None
    selected = decode(read(marker, 131072)).get("simulation")
    if selected is None:
        return None
    require(selected == PACKAGE and pin == unified.PACKAGE)
    return cached(home)


def remote(source, name, limit, legacy=False):
    folder, commit = ("research/unified/candidate", unified.COMMIT) if legacy else (FOLDER, COMMIT)
    return source._read(API, f"/contents/{folder}/{name}?ref={commit}", RAW, limit)


def connect():
    source = ModelSource()
    require(source.identity() is True)
    return source


def check_update(manager):
    manager.progress("正在核对私仓的 ProvMO 0.2 模型索引")
    inspect(remote(connect(), "current.json", 4096))
    installed = manager.report().get("simulationBuild") == BUILD
    message = "ProvMO 0.2 已核验，无需更新" if installed else "已发现 ProvMO 0.2 · BTC 180 秒研究版"
    manager.commit("model", message, simulationOffer=OFFER)
    return message, OFFER


def restore(manager):
    with exclusive(manager.home, unified.LOCK):
        require(
            manager.state.get("simulation") == PACKAGE
            and unified.state(manager.home) == unified.PACKAGE
        )
        unified.cached(manager.home)
        message = "已回退至 ProvMO 0.1 双周期，保留 0.2 离线副本。"
        manager.commit(
            "model",
            message,
            simulation=None,
            simulationOffer=None,
            priorResearch=PACKAGE,
            researchModel=None,
        )
    return message


def install(manager, offer):
    from .manager import atomic

    require(offer == manager.state.get("simulationOffer") == OFFER, "请重新检查 ProvMO 0.2 版本")
    require(manager.state.get("model") in (None, PIN), "请先核对本机 Daily 版本")
    require(manager.state.get("simulation") in (None, PACKAGE))
    unified.state(manager.home)
    source = connect()
    index = remote(source, "current.json", 4096)
    inspect(index)
    pending = []
    try:
        cached(manager.home)
    except (OSError, ValueError):
        manager.progress("下载并核对 ProvMO 0.2 纯数据包")
        raw = remote(source, NAME, SIZE)
        verify(index, raw)
        pending.append((BUILD, NAME, index, raw))
    try:
        unified.cached(manager.home)
    except (OSError, ValueError):
        manager.progress("准备可离线回退的 0.1 双周期副本")
        old_index = remote(source, "current.json", 4096, True)
        trusted(old_index, unified.INDEX)
        old = remote(source, unified.NAME, unified.SIZE, True)
        unified.verify(old_index, old)
        pending.append(("unified", unified.NAME, old_index, old))
    with exclusive(manager.home, unified.LOCK):
        for subdir, name, idx, package in pending:
            folder = private(manager.space / subdir)
            atomic(folder / name, package)
            atomic(folder / "current.json", idx)
        unified.cached(manager.home)
        cached(manager.home)
        message = "已安装 ProvMO 0.2，保留 0.1。仅用于研究对照，未启动会话。"
        manager.commit(
            "model",
            message,
            simulation=PACKAGE,
            unified=unified.PACKAGE,
            simulationOffer=None,
            priorResearch=manager.state.get("researchModel") or unified.PACKAGE,
            researchModel=None,
        )
    return message
