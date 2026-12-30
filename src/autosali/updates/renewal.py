"""用户订阅的 900 秒权重。联网只在单独的更新进程内，运行会话从不读回新选择。"""

import os
import time
from pathlib import Path

from autosali.abi.contracts import Grid
from autosali.local import exclusive
from autosali.settings import data_home

from .deployment import _file, verify
from .manager import Manager, atomic
from .model_source import ModelSource
from .payload import decode, read, require, trusted, version
from .replay_contract import LIMIT
from .replay_package import discover
from .targets import DYNAMIC, RENEWABLE, renewal_contract

GRID = Grid(900, 84600000)
ROOT = Path(__file__).resolve().parents[3]
BAD = "候选权重的版本、用途或有效期不符合接续要求"
WAIT = "尚未发布可自动衔接的签名权重"
FAIL = "未能核实接续包，请在更新中心检查网络、授权与签名。"


def state(home):
    file = home / "updates" / "state.json"
    return decode(read(file, 131072)) if file.exists() else {}


def now():
    return time.time_ns() // 1000000


def rank(offer):
    return version(offer["version"]), offer["revision"]


def suitable(selected, candidate):
    require(
        candidate["schema"] == RENEWABLE
        and selected.get("schema") in ("provmo.simulation.bcd.index.v4", RENEWABLE)
        and rank(candidate) > rank(selected)
        and candidate["digest"] != selected["digest"]
        and candidate["until"] > selected["until"]
        and candidate["first"] >= selected["first"]
        and selected.get("targetPolicy") == candidate.get("targetPolicy")
        and candidate.get("targetPolicy") is not None,
        BAD,
    )
    renewal_contract(candidate.get("renewal"))


def needs_refresh(selected, successor, at):
    # 比较实际目标格，跳过日历禁止的跨日时刻。
    target = GRID.next(max(at, selected["until"] - 1))
    return not successor or not successor["first"] <= target < successor["until"]


def current(manager, selected):
    return (
        manager.state.get("followDeployment") is True
        and manager.state.get("deployment") == selected
    )


def stage(home, source=None):
    """先验签和复算，后加锁。并发停用、选版或回退优先。"""
    earlier = state(home)
    selected = earlier.get("deployment")
    if not selected or earlier.get("followDeployment") is not True:
        return
    status, candidate, raw = FAIL, None, None
    try:
        source = source or ModelSource()
        offer, _ = discover(source, deployment=True)
        if offer["digest"] == selected["digest"] or offer.get("schema") != RENEWABLE:
            status = WAIT
        else:
            suitable(selected, offer)
            latest, body = discover(source, download=True, deployment=True)
            require(latest == offer, BAD)
            info = verify(body, offer, now())
            require(info["runtime"] == DYNAMIC, BAD)
            candidate, raw = offer, body
            status = (
                "后续权重与当前权重之间有空档，将继续检查。缺少覆盖的目标不能新增。"
                if needs_refresh(selected, offer, now())
                else "已校验后续权重，等待下一个未覆盖的目标"
            )
    except (ValueError, KeyError, TypeError, OSError, ArithmeticError, RecursionError):
        pass
    with exclusive(home, "update.lock"):
        mgr = Manager(home, ROOT)
        if not current(mgr, selected):
            return
        if candidate:
            prev = mgr.state.get("nextDeployment")
            if prev == candidate and earlier.get("nextDeployment") == prev:
                try:
                    trusted(read(_file(home, prev["digest"]), LIMIT), prev["digest"])
                except (ValueError, OSError):
                    pass
                else:
                    return
            if prev and (
                (
                    not needs_refresh(selected, prev, now())
                    and needs_refresh(selected, candidate, now())
                )
                or rank(candidate) < rank(prev)
                or (rank(candidate) == rank(prev) and candidate != prev)
            ):
                return
            manual = mgr.state.get("deploymentOffer")
            if manual and rank(manual) >= rank(candidate) and candidate != manual:
                return
            dest = _file(home, candidate["digest"])
            atomic(dest, raw)
            trusted(read(dest, LIMIT), candidate["digest"])
            mgr.commit("model", status, nextDeployment=candidate, renewalStatus=status)
        elif mgr.state.get("renewalStatus") != status and not mgr.state.get("nextDeployment"):
            mgr.commit("model", status, renewalStatus=status)


def discard_unusable(home, old, new, message):
    """损坏或失效的后继不能永久占住接续位，不删除任何已安装文件。"""
    with exclusive(home, "update.lock"):
        mgr = Manager(home, ROOT)
        if current(mgr, old) and mgr.state.get("nextDeployment") == new:
            mgr.commit("model", message, nextDeployment=None, renewalStatus=message)


def activate(home, at):
    """按第一个原权重无法覆盖的合法预测目标衔接，无需等旧包到期后再联网。"""
    prior = state(home)
    old, new = prior.get("deployment"), prior.get("nextDeployment")
    if prior.get("followDeployment") is not True or not old or not new:
        return False
    target = GRID.next(at)
    try:
        suitable(old, new)
        if target >= new["until"]:
            discard_unusable(home, old, new, "后续权重已失效，等待重新检查")
            return False
        if target < max(old["until"], new["first"]):
            return False
        raw = read(_file(home, new["digest"]), LIMIT)
        trusted(raw, new["digest"])
        require(verify(raw, new, at)["runtime"] == DYNAMIC, BAD)
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, RecursionError):
        discard_unusable(home, old, new, FAIL)
        raise
    with exclusive(home, "update.lock"):
        mgr = Manager(home, ROOT)
        if not current(mgr, old) or mgr.state.get("nextDeployment") != new:
            return False
        trusted(read(_file(home, new["digest"]), LIMIT), new["digest"])
        message = "已接续已核验的 15 分钟权重，原会话保持原快照。"
        mgr.commit(
            "model",
            message,
            deployment=new,
            priorDeployment=old,
            deploymentOffer=new,
            nextDeployment=None,
            renewalStatus=message,
        )
    return True


if __name__ == "__main__":
    os.umask(0o077)
    try:
        stage(data_home())
    except (ValueError, KeyError, TypeError, ArithmeticError, RecursionError, OSError):
        raise SystemExit(1) from None
