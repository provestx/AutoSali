"""已发布、定期失效的官方模拟预测数据。安装不启用策略，现有场次持有不可变副本。"""

import json
import re
import time
from dataclasses import asdict, dataclass

from autosali.local import private

from .components import CHANGED
from .model_source import ModelSource
from .payload import decode, fields, read, require, trusted, version
from .replay_contract import LIMIT
from .replay_package import discover, isolated

OPS = {
    "checkDeployment",
    "installDeployment",
    "revertDeployment",
    "rollbackDeployment",
    "storeDeployment",
    "selectDeployment",
    "followDeployment",
    "pinDeployment",
    "checkModels",
}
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

    def batch(self, items, catalog, *, clock):
        from autosali.okx.demo_clock import ExchangeTime

        require(isinstance(clock, ExchangeTime), "未取得有效交易所校时锚点")
        clock = clock.snapshot()
        current = clock.now()
        margin = clock.anchor.uncertainty
        target = items[0]["request"]["target_start_ms"]
        require(target - 5000 <= current < target, "不在实际签发窗口内")
        # 只等到真实时钟的不确定区间完全进入签发窗，绝不改写开始时刻。
        delay = target - 5000 + margin - current
        if delay > 0:
            time.sleep(delay / 1000)
        require(clock.now() - margin >= target - 5000, "尚未进入可信签发窗口")
        row = json.dumps(
            {"items": items, "catalog": catalog, "clock": asdict(clock.anchor)},
            allow_nan=False,
            separators=(",", ":"),
        ).encode()
        # 每批共用目标截止，预留核验与两次真实落账时间，超时绝不执行。
        budget = (target - clock.now() - margin - 150) / 1000
        require(budget > 0, "签发剩余时间不足，已停止本格推理")
        return isolated(self.raw, self.offer, row, mode="batch", timeout=budget)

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
    out = {
        "available": manager.state.get("deploymentOffer"),
        "installed": selected,
        "following": manager.state.get("followDeployment") is True,
        "renewalStatus": manager.state.get("renewalStatus"),
    }
    for field, key in (("saved", "savedDeployment"), ("staged", "nextDeployment")):
        item = manager.state.get(key)
        if item and item != selected:
            try:
                trusted(read(_file(manager.home, item["digest"]), LIMIT), item["digest"])
                out[field] = item
            except (ValueError, OSError):
                out["renewalStatus"] = "候选副本损坏，请重新核验或安装"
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
    if op == "checkModels":
        from ..settings import Rejected
        from . import model_library

        require(set(request) <= {"op", "channel", "confirmed"})
        notes, offer, succeeded = [], None, False
        for operation, run, title in (
            ("checkDeployment", execute, "15 分钟"),
            ("checkComponents", model_library.execute, "通用目录"),
        ):
            try:
                message, found = run(manager, {"op": operation, "channel": "model"})
                notes.append(message)
                succeeded = True
                offer = found or offer
            except (ValueError, TypeError, ArithmeticError, KeyError, OSError) as exc:
                notes.append(
                    title
                    + "检查失败 · "
                    + (str(exc) if isinstance(exc, Rejected) else "来源或格式未核实")
                )
        require(succeeded, "。".join(notes))
        return "。".join(notes), offer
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
    if op in ("followDeployment", "pinDeployment"):
        from .targets import DYNAMIC

        fields(request, *keys)
        require(selected and selected["digest"] == request["digest"], CHANGED)
        follow = op == "followDeployment"
        if follow:
            raw = read(_file(manager.home, selected["digest"]), LIMIT)
            info = isolated(raw, selected, mode="deployment")
            require(info["runtime"] == DYNAMIC, "请先选择开放候选模型")
        message = "已开启 15 分钟签名权重接续" if follow else "已固定当前权重，过期后停止新增"
        manager.commit(
            "model", message, followDeployment=follow, nextDeployment=None, renewalStatus=None
        )
        return message, None
    if op == "selectDeployment":
        fields(request, *keys, "target")
        saved = manager.state.get("savedDeployment")
        require(
            saved and saved["digest"] == request["digest"] and saved["commit"] == request["target"],
            CHANGED,
        )
        verify(read(_file(manager.home, saved["digest"]), LIMIT), saved, time.time_ns() // 1000000)
        message = "已选择 15 分钟模型。运行场次及其他周期保持不变。"
        manager.commit(
            "model",
            message,
            deployment=saved,
            priorDeployment=selected,
            savedDeployment=None,
            nextDeployment=None,
            followDeployment=False,
            renewalStatus=None,
        )
        return message, None
    if op in ("installDeployment", "storeDeployment"):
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
        if op == "storeDeployment":
            message = f"已通过 {result['verified']} 组复算。选择后启用 15 分钟观察。"
            manager.commit("model", message, savedDeployment=offer)
            return message, None
        message = f"15 分钟部署包已安装并通过 {result['verified']} 组复算。新会话仍须单独确认。"
        previous = (
            selected
            if selected and selected["digest"] != offer["digest"]
            else manager.state.get("priorDeployment")
        )
        if previous and previous["digest"] == offer["digest"]:
            previous = None
        manager.commit(
            "model",
            message,
            deployment=offer,
            priorDeployment=previous,
            savedDeployment=None,
            nextDeployment=None,
            followDeployment=False,
            renewalStatus=None,
        )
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
        manager.commit(
            "model",
            message,
            deployment=prior,
            priorDeployment=None,
            nextDeployment=None,
            followDeployment=False,
            renewalStatus=None,
        )
        return message, None
    fields(request, *keys)
    require(
        op == "revertDeployment" and selected and request["digest"] == selected["digest"], CHANGED
    )
    message = "已停用新场次的 15 分钟部署，原有模型、历史资料和在运行场次保持不变"
    manager.commit(
        "model",
        message,
        deployment=None,
        priorDeployment=selected,
        nextDeployment=None,
        followDeployment=False,
        renewalStatus=None,
    )
    return message, None
