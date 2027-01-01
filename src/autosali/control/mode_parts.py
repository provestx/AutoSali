"""仅用于离线选择。管理循环核实窗口和会话，网络工作不占用会话线程。"""

import asyncio
import sqlite3

from autosali.abi import mode_release as release
from autosali.abi.contracts import Grid
from autosali.okx.wire import now_ms
from autosali.settings import Rejected
from autosali.strategies.intent import Policy
from autosali.updates import components
from autosali.updates.payload import decode, fields, require


def catalog(mode):
    try:
        _, doc, strategies, _ = release.discover()
    except release.Unavailable:
        return []
    options = []
    for pin, row in doc["entries"].items():
        if row["mode"] == mode and pin not in doc["revoked"]:
            options.append({"pin": pin, "role": row["role"], "label": row["version"]})
    for pin, row in components.catalog(strategies["index"], "strategy").items():
        if pin in doc["revoked"] or row["manifest"].get("schema") != "autosali.intent.v1":
            continue
        try:
            rule = Policy.parse(row["manifest"])
        except Rejected:
            continue
        if release.MODES[mode] in rule.horizons and rule.engine == "probability-mean.v1":
            options.append({"pin": pin, "role": "strategy", "label": rule.id + " " + rule.version})
    return options


async def dispatch(control, req, window, peer):
    require(
        control.managed
        and control.window
        and window
        and not control.stopping
        and control.demo is not None
        and control.account is None,
        "仅限本机模拟管理窗口",
    )
    mode = req.get("mode")
    action = req.get("action")
    require(mode in release.MODES and action in ("list", "apply", "rollback"), "模式或换件操作无效")
    fields(
        req,
        "op",
        "mode",
        "action",
        *(("generation", "confirmed", "pins", "seats") if action != "list" else ()),
    )
    require(not getattr(control, "parts_busy", False), "换件核验中")
    control.parts_busy = True
    try:
        from .server import directory

        slots = release.Slots(directory() / "mode-parts.sqlite")
        control.lease.heartbeat()
        if action == "list":
            options = await asyncio.wait_for(asyncio.to_thread(catalog, mode), 120)
        else:
            require(req["confirmed"] is True and control.demo.can_restart(), "请在空场核清后选择")
            revision = control.demo.revision
            target = Grid(release.MODES[mode]).next(now_ms())
            undo = action == "rollback"
            require(
                type(req["pins"]) is list and (not undo or not req["pins"]), "回退只允许同模式前代"
            )
            stage = await asyncio.wait_for(
                asyncio.to_thread(
                    slots.stage,
                    mode,
                    req["generation"],
                    target,
                    pins=None if undo else req["pins"],
                    seats=req["seats"],
                    rollback=undo,
                ),
                120,
            )
            control.window_request({"_window": window}, peer)
            require(
                not control.stopping
                and control.demo.can_restart()
                and revision == control.demo.revision
                and now_ms() < target,
                "场次、窗口或目标已变化",
            )
            stage()
            options = []
        generation, current, previous = slots.snapshot(mode)
        pins, seats = decode(current) if current else ([], 5)
        return {
            "parts": {
                "scope": "offline",
                "mode": mode,
                "generation": generation,
                "current": pins,
                "seats": seats,
                "canRollback": previous is not None,
                "options": options,
            }
        }
    except (ValueError, KeyError, TypeError, RuntimeError, sqlite3.Error, OSError) as exc:
        raise Rejected("离线目录、兼容性或空场边界核验未通过，请刷新选择") from exc
    finally:
        control.parts_busy = False
