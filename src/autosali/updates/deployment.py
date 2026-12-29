"""已发布、定期失效的官方模拟预测数据。安装不启用策略，现有场次持有不可变副本。"""

import json
import re
import time
from dataclasses import dataclass

from autosali.local import private

from .components import CHANGED
from .model_source import ModelSource
from .payload import decode, fields, read, require, trusted, version
from .replay_contract import LIMIT
from .replay_package import discover, isolated

OPS = {"checkDeployment", "installDeployment", "revertDeployment", "rollbackDeployment"}
EXPIRED = "模拟部署权重尚未冻结或已过期，请在更新中心核对。原仓保护与退出保持有效。"


@dataclass(frozen=True)
class Deployment:
    offer: dict
    raw: bytes
    info: dict

    @property
    def capability(self):
        from autosali.abi.contracts import LIST, OPEN, Capability, Grid

        from .research_replay import BTC

        return Capability(
            self.digest,
            self.offer["build"],
            Grid(self.info["horizon"], 84600000),
            (BTC,),
            tuple(s for s in (self.info["routes"] or {}) if s != BTC),
            self.info["first"],
            self.info["until"],
            "okx-demo",
            OPEN if self.info["openUniverse"] else LIST,
        )

    def batch(self, items, catalog):
        row = json.dumps(
            {"items": items, "catalog": catalog}, allow_nan=False, separators=(",", ":")
        ).encode()
        return isolated(self.raw, self.offer, row, mode="batch")

    @property
    def digest(self):
        return self.offer["digest"]

    def valid(self, t):
        return self.offer["first"] <= t < self.offer["until"]

    def predict(self, request, *, preview=False):
        row = json.dumps(request, allow_nan=False, separators=(",", ":")).encode()
        return isolated(self.raw, self.offer, row, mode="preview" if preview else "scheduled")


def _file(home, digest):
    require(re.fullmatch("[a-f0-9]{64}", digest), CHANGED)
    return private(private(home / "updates") / "deployment") / (digest + ".zip")


def verify(raw, offer, at):
    info = isolated(raw, offer, mode="deployment")
    require(
        all(offer[k] == info[k] for k in ("first", "until", "build")) and info["verified"] > 0,
        CHANGED,
    )
    require(info["frozen"] <= at < info["until"], EXPIRED)
    return info


def load(home, digest, at):
    state = decode(read(home / "updates" / "state.json", 131072))
    offer = state.get("deployment")
    require(offer and offer["digest"] == digest, CHANGED)
    raw = read(_file(home, digest), LIMIT)
    return Deployment(offer, raw, verify(raw, offer, at))


def report(manager):
    selected = manager.state.get("deployment")
    out = {"available": manager.state.get("deploymentOffer"), "installed": selected}
    previous = manager.state.get("priorDeployment")
    if previous and previous["until"] > time.time_ns() // 1000000:
        out["previous"] = previous
    if selected:
        try:
            trusted(read(_file(manager.home, selected["digest"]), LIMIT), selected["digest"])
            out["expired"] = time.time_ns() // 1000000 >= selected["until"]
        except (ValueError, OSError):
            out["damaged"] = True
    return out


def execute(manager, request):
    from .manager import atomic

    selected = manager.state.get("deployment")
    op = request["op"]
    if op == "checkDeployment":
        require(set(request) <= {"op", "channel", "confirmed"})
        manager.progress("核对官方模拟部署的签名提交、模型摘要及有效期")
        candidate, _ = discover(ModelSource(), deployment=True)
        require(candidate["until"] > time.time_ns() // 1000000, EXPIRED)
        for key in ("deployment", "deploymentOffer"):
            previous = manager.state.get(key)
            if previous:
                require(
                    (version(candidate["version"]), candidate["revision"])
                    > (version(previous["version"]), previous["revision"])
                    or (
                        candidate["digest"] == previous["digest"]
                        and candidate["build"] == previous["build"]
                    ),
                    CHANGED,
                )
        message = "已核对 900 秒官方模拟预测包，安装不启动会话"
        manager.commit("model", message, deploymentOffer=candidate)
        return message, None
    require(request.get("confirmed") is True, "需确认模拟部署操作")
    keys = ("op", "channel", "confirmed", "digest")
    if op == "installDeployment":
        fields(request, *keys, "target")
        pending = manager.state.get("deploymentOffer")
        require(
            pending
            and pending["digest"] == request["digest"]
            and pending["commit"] == request["target"],
            CHANGED,
        )
        offer, raw = discover(ModelSource(), download=True, deployment=True)
        require(offer == pending, CHANGED)
        result = verify(raw, offer, time.time_ns() // 1000000)
        path = _file(manager.home, offer["digest"])
        atomic(path, raw)
        trusted(read(path, LIMIT), offer["digest"])
        message = f"15 分钟部署包已安装并通过 {result['verified']} 组复算。新会话仍须单独确认。"
        previous = (
            selected
            if selected and selected["digest"] != offer["digest"]
            else manager.state.get("priorDeployment")
        )
        if previous and previous["digest"] == offer["digest"]:
            previous = None
        manager.commit("model", message, deployment=offer, priorDeployment=previous)
        return message, None
    if op == "rollbackDeployment":
        fields(request, *keys, "target")
        prior = manager.state.get("priorDeployment")
        require(
            prior and prior["digest"] == request["digest"] and prior["commit"] == request["target"],
            CHANGED,
        )
        raw = read(_file(manager.home, prior["digest"]), LIMIT)
        verify(raw, prior, time.time_ns() // 1000000)
        message = "已恢复上一份有效部署。当前会话与策略选择保持不变。"
        manager.commit("model", message, deployment=prior, priorDeployment=None)
        return message, None
    fields(request, *keys)
    require(
        op == "revertDeployment" and selected and request["digest"] == selected["digest"], CHANGED
    )
    message = "已停用新场次的 15 分钟部署，原有模型、历史资料和在运行场次保持不变"
    manager.commit("model", message, deployment=None, priorDeployment=selected)
    return message, None
