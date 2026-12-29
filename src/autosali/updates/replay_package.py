"""签名发行树中的历史研究数据。永不写入模型选择、观察采集、策略偏好或会话快照。"""

import json
import re
import subprocess
import sys
from pathlib import Path

from autosali.local import private
from autosali.settings import Rejected

from .components import CHANGED
from .delivery import verified_commit
from .model_source import SOURCE, ModelSource
from .payload import decode, fields, read, require, trusted, version
from .replay_contract import LIMIT, MAX_ROW, MODE

OPS = {"checkReplay", "importReplay", "runReplay", "revertReplay"}
ERROR = "历史包复算失败。请核对权重、历史月份、连续分钟线和就绪时间"


def discover(source, *, download=False):
    require(source.identity() is True, SOURCE)
    release = source._json("/releases/latest")
    tag = release.get("tag_name")
    require(
        isinstance(tag, str)
        and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag)
        and release["draft"] is release["prerelease"] is False
        and release["author"]["id"] == 306046961,
        SOURCE,
    )
    v = tag[1:]
    version(v)
    ref = source._json("/git/ref/tags/" + tag)
    require(ref["ref"] == "refs/tags/" + tag and ref["object"]["type"] == "commit", SOURCE)
    oid = ref["object"]["sha"]
    require(re.fullmatch("[0-9a-f]{40}", oid), SOURCE)
    commit, tree = verified_commit(source._json("/commits/" + oid))
    require(commit == oid, SOURCE)
    for part in ("releases", "simulation", v + "-r1"):
        child = source._tree(tree).get(part)
        require(
            child and child["type"] == "tree" and child["mode"] == "040000",
            "当前发布没有可核验的独立历史包",
        )
        tree = child["sha"]
    source._files = source._tree(tree)
    index = decode(source._blob(source._file("current.json", 8192)))
    stem = "ProvMO-" + v + "-simulation-r1"
    name = stem + ".zip"
    files = index["files"]
    require(
        index["schema"] == "provmo.simulation.bcd.index.v1"
        and index["product"] == "ProvMO"
        and index["channel"] == "historical-simulation"
        and index["version"] == v
        and index["build"] == v + "-simulation-r1"
        and index["filename"] == name
        and type(index["bytes"]) is int
        and 0 < index["bytes"] <= LIMIT
        and index["horizon_seconds"] == 900
        and index["sha256"] == files[name]
        and index["signed_component"]
        is index["auto_install"]
        is index["live_enabled"]
        is index["execution_enabled"]
        is False,
        MODE,
    )
    offer = {
        "version": v,
        "commit": commit,
        "bytes": index["bytes"],
        "digest": files[name],
        "modelSha256": files[stem + ".weights.json"],
        "manifestSha256": files[stem + ".manifest.json"],
    }
    require(
        all(
            re.fullmatch("[0-9a-f]{64}", offer[k])
            for k in ("digest", "modelSha256", "manifestSha256")
        ),
        SOURCE,
    )
    blob = source._file(name, LIMIT)
    require(blob["size"] == offer["bytes"], SOURCE)
    if not download:
        return offer, None
    package = source._blob(blob)
    trusted(package, offer["digest"])
    return offer, package


def isolated(raw, offer, row=b""):
    trusted(raw, offer["digest"])
    require(len(raw) == offer["bytes"] <= LIMIT and len(row) <= MAX_ROW)
    control = json.dumps(offer).encode() + b"\n"
    require(len(control) < 4096)
    try:
        result = subprocess.run(
            [sys.executable, "-IBS", str(Path(__file__).resolve().with_name("replay_worker.py"))],
            input=control + raw + row,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd="/",
            env={},
            timeout=10,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise Rejected("历史包复算超时，已停止本次试算") from None
    require(result.returncode == 0 and 0 < len(result.stdout) <= 8192, ERROR)
    return decode(result.stdout)


def _file(manager, offer):
    token = offer["digest"]
    require(re.fullmatch("[0-9a-f]{64}", token), SOURCE)
    return private(manager.space / "historical") / (token + ".zip")


def report(manager):
    current = manager.state.get("historical")
    result = {"available": manager.state.get("historicalOffer")}
    if current:
        offer = current["offer"]
        result.update(current)
        try:
            trusted(read(_file(manager, offer), LIMIT), offer["digest"])
        except (ValueError, OSError):
            result["damaged"] = True
            result.pop("example", None)
    return result


def execute(manager, request):
    from .manager import atomic

    op = request["op"]
    current = manager.state.get("historical")
    old = manager.state.get("historicalPrevious")
    if op == "checkReplay":
        require(set(request) <= {"op", "channel", "confirmed"})
        manager.progress("正在核对 ProvMO 正式标签、签名提交及独立历史包")
        offer, _ = discover(ModelSource())
        for saved in (current, old):
            if saved:
                before = saved["offer"]
                require(
                    version(offer["version"]) > version(before["version"]) or offer == before,
                    CHANGED,
                )
        message = "已核对 ProvMO " + offer["version"] + " 历史包，仅供本机离线复算"
        manager.commit("model", message, historicalOffer=offer)
        return message, None
    keys = ("op", "channel", "confirmed", "digest")
    if op == "runReplay":
        fields(request, *keys, *(["file"] if "file" in request else []))
        require(current and current["offer"]["digest"] == request["digest"], CHANGED)
        offer = current["offer"]
        row = read(Path(request["file"]), MAX_ROW) if "file" in request else b""
        info = isolated(read(_file(manager, offer), LIMIT), offer, row)
        # 本机输入和预测不写入更新日志或出站请求。
        manager.replay_result = info["example"]
        return ("已用历史输入完成离线复算" if row else "已复算全部黄金样例，下方显示全头样例"), None
    require(request.get("confirmed") is True, "请先确认本机历史包操作")
    if op == "importReplay":
        fields(request, *keys, "target")
        pending = manager.state.get("historicalOffer")
        require(
            pending
            and pending["digest"] == request["digest"]
            and pending["commit"] == request["target"],
            CHANGED,
        )
        offer, raw = discover(ModelSource(), download=True)
        require(offer == pending, CHANGED)
        manager.progress("核对五个数据文件，在独立进程复算历史样例")
        info = isolated(raw, offer)
        target = _file(manager, offer)
        atomic(target, raw)
        trusted(read(target, LIMIT), offer["digest"])
        prior = current if current and current["offer"] != offer else old
        message = "历史包已下载并通过复算，未更改当前模型"
        manager.commit(
            "model", message, historical={"offer": offer, **info}, historicalPrevious=prior
        )
        return message, None
    fields(request, *keys)
    require(
        op == "revertReplay" and current and current["offer"]["digest"] == request["digest"],
        CHANGED,
    )
    if old:
        offer = old["offer"]
        old = {"offer": offer, **isolated(read(_file(manager, offer), LIMIT), offer)}
    message = "已恢复上一历史包" if old else "已退出历史复算，原模型保持不变"
    manager.commit("model", message, historical=old, historicalPrevious=None)
    return message, None
