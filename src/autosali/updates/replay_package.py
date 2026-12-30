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
from .model_source import API, JSON, SOURCE, ModelSource
from .payload import decode, fields, read, require, sha, trusted, version
from .replay_contract import LIMIT, MAX_ROW, MODE
from .targets import RENEWABLE, renewal

DEPLOYMENT_INDEXES = frozenset(f"provmo.simulation.bcd.index.v{i}" for i in (2, 3, 4, 5))
INCOMPATIBLE = "当前部署需要新的模型运行时，未找到签名指定且可用的兼容版本"
OPS = {"checkReplay", "importReplay", "runReplay", "revertReplay"}
ERROR = "历史包复算失败。请核对权重、历史月份、连续分钟线和就绪时间"


def _deployment_options(source):
    """按页核对独立模拟通道。签名锚定的兼容前版不一定在首屏。"""
    first = "/releases?per_page=20"
    options, seen, pages = [], set(), set()
    page = 1
    # 所有页共用 ModelSource 的读取时限及重试预算。只在固定 API 上构造下一页。
    while True:
        path = first if page == 1 else f"{first}&page={page}"
        raw = source._read(API, path, JSON, 512 * 1024)
        digest = sha(raw)
        require(digest not in pages, "发行目录分页重复，请重新检查")
        pages.add(digest)
        items = decode(raw)
        require(isinstance(items, list) and len(items) <= 20, SOURCE)
        for release in items:
            require(type(release) is dict and type(release.get("draft")) is bool, SOURCE)
            if release["draft"]:
                continue
            tag = release.get("tag_name")
            require(type(tag) is str, SOURCE)
            require(tag not in seen, "发行目录分页重复，请重新检查")
            seen.add(tag)
            if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+-r[1-9][0-9]{0,4}", tag):
                # 独立模拟通道有合法预发布，不能据此让通用或历史模型取得权限。
                require(type(release.get("prerelease")) is bool, SOURCE)
                options.append(
                    {
                        k: release.get(k)
                        for k in ("tag_name", "draft", "prerelease", "author", "target_commitish")
                    }
                )
        if len(items) < 20:
            return options
        page += 1


def discover(source, *, download=False, deployment=False):
    require(source.identity() is True, SOURCE)
    options = []
    if deployment:
        options = _deployment_options(source)
        require(options, "未发现已正式签发的当前模拟预测包")
        release = max(
            options,
            key=lambda r: (
                version(r["tag_name"].split("-")[0][1:]),
                int(r["tag_name"].split("-r")[1]),
            ),
        )
    else:
        release = source._json("/releases/latest")
    return _release(source, release, deployment, download, options)


def _release(source, release, deployment, download, options, *, pin=None):
    tag = release.get("tag_name")
    require(
        isinstance(tag, str)
        and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-(?:simulation-)?r[1-9][0-9]{0,4})?", tag)
        and release["draft"] is False
        and (deployment or release["prerelease"] is False)
        and release["author"]["id"] == 306046961,
        SOURCE,
    )
    v = tag[1:].partition("-")[0]
    version(v)
    ref = source._json("/git/ref/tags/" + tag)
    require(ref["ref"] == "refs/tags/" + tag and ref["object"]["type"] == "commit", SOURCE)
    oid = ref["object"]["sha"]
    require(re.fullmatch("[0-9a-f]{40}", oid), SOURCE)
    signed = source._json("/commits/" + oid)
    commit, tree = verified_commit(signed)
    require(commit == oid and (not pin or commit == pin["commit"]), SOURCE)
    for part in ("releases", "simulation"):
        child = source._tree(tree).get(part)
        require(
            child and child["type"] == "tree" and child["mode"] == "040000",
            "当前发布没有可核验的独立历史包",
        )
        tree = child["sha"]
    folders = source._tree(tree)
    revisions = {
        int(k.rsplit("r", 1)[1]): item
        for k, item in folders.items()
        if re.fullmatch(re.escape(v) + r"-r[1-9][0-9]{0,4}", k)
    }
    revision = int(tag.split("-r")[1]) if deployment else 1
    if deployment:
        require(revision >= 2, "最新正式发行尚未提供当前模拟部署包")
    child = revisions.get(revision)
    require(child and child["type"] == "tree" and child["mode"] == "040000", SOURCE)
    source._files = source._tree(child["sha"])
    raw_index = source._blob(source._file("current.json", 8192))
    if pin:
        trusted(raw_index, pin.get("index_sha256"))
    index = decode(raw_index)
    stem = f"ProvMO-{v}-simulation-r{revision}"
    name = stem + ".zip"
    files = index["files"]
    require(
        index["product"] == "ProvMO"
        and index["version"] == v
        and index["build"] == f"{v}-simulation-r{revision}"
        and index["filename"] == name
        and type(index["bytes"]) is int
        and 0 < index["bytes"] <= LIMIT
        and index["horizon_seconds"] == 900
        and index["sha256"] == files[name]
        and index["live_enabled"] is index["execution_enabled"] is False,
        MODE,
    )
    renewable = renewal(index)
    require(deployment or not renewable, MODE)
    if deployment:
        require(
            type(index["revision"]) is int
            and index["revision"] == revision
            and index["environment"] == "okx-demo"
            and index["realtime_inference"] is True,
            MODE,
        )
        if index["schema"] not in DEPLOYMENT_INDEXES:
            # 只沿已签名索引明确锚定的上一发行退一步。签名、散列或有效期失败均不降级。
            rollback = index.get("rollback")
            require(
                options
                and re.fullmatch(r"provmo\.simulation\.bcd\.index\.v[1-9][0-9]*", index["schema"])
                and isinstance(rollback, dict)
                and re.fullmatch("[a-f0-9]{40}", rollback.get("commit", "")),
                INCOMPATIBLE,
            )
            previous = [
                r
                for r in options
                if r.get("target_commitish") == rollback["commit"]
                and r["tag_name"].startswith("v" + v + "-r")
                and int(r["tag_name"].rsplit("-r", 1)[1]) < revision
            ]
            require(len(previous) == 1, INCOMPATIBLE)
            return _release(source, previous[0], True, download, [], pin=rollback)
        if (
            index["schema"] in DEPLOYMENT_INDEXES
            and index["schema"] != "provmo.simulation.bcd.index.v2"
        ):
            label = f"ProvMO-Simulation-R{revision}-Index-SHA256"
            message = signed["commit"]["message"]
            pins = re.findall(rf"^{label}: ([0-9a-f]{{64}})$", message, re.MULTILINE)
            require(message.count(label) == len(pins) == 1, "签名提交缺少唯一模拟部署索引摘要")
            trusted(raw_index, pins[0])
        if index["schema"] in ("provmo.simulation.bcd.index.v4", RENEWABLE):
            from .targets import DYNAMIC, validate_routes

            validate_routes(
                {
                    "runtime": DYNAMIC,
                    "native_symbol": "BTC-USDT-SWAP",
                    "target_policy": index["target_policy"],
                    "horizon_seconds": index["horizon_seconds"],
                },
                {},
            )
    else:
        require(
            index["schema"] == "provmo.simulation.bcd.index.v1"
            and index["channel"] == "historical-simulation"
            and index["signed_component"] is False,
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
    if deployment:
        if renewable:
            offer["renewal"] = index["renewal"]
        if index.get("target_policy"):
            offer["targetPolicy"] = index["target_policy"]
        offer.update(
            schema=index["schema"],
            first=index["valid_from_ms"],
            until=index["valid_until_ms"],
            build=index["build"],
            revision=revision,
            prerelease=release["prerelease"],
        )
    blob = source._file(name, LIMIT)
    require(blob["size"] == offer["bytes"], SOURCE)
    if not download:
        return offer, None
    package = source._blob(blob)
    trusted(package, offer["digest"])
    return offer, package


def isolated(raw, offer, row=b"", *, mode="historical", timeout=4.8):
    trusted(raw, offer["digest"])
    require(len(raw) == offer["bytes"] <= LIMIT and len(row) <= MAX_ROW)
    control = json.dumps(offer).encode() + b"\n"
    require(len(control) < 4096)
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-IBS",
                str(Path(__file__).resolve().with_name("replay_worker.py")),
                mode,
            ],
            input=control + raw + row,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd="/",
            env={},
            timeout=min(4.8, timeout) if mode == "batch" else 10,
            check=False,
        )
    except subprocess.TimeoutExpired:
        if mode == "batch":
            raise Rejected("批次未在本格时间预算内完成，已停止推理") from None
        raise Rejected("历史包复算超时，已停止本次试算") from None
    require(
        result.returncode == 0
        and 0 < len(result.stdout) <= (1024 * 1024 if mode == "batch" else 16384),
        ERROR if mode == "historical" else "部署包、有效期、实际时钟或输入未通过核验",
    )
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
