"""空场安装与回退，网络期间不持有会话锁。"""

import asyncio
import sqlite3

from autosali.abi import flow_install
from autosali.abi.forecast_group import REVIEW
from autosali.demo_three_strategy import CASH
from autosali.okx.wire import now_ms
from autosali.settings import Rejected
from autosali.strategies.modules import DEFAULT, Library
from autosali.updates.payload import fields, require


def _load(version, manifest, target):
    material = flow_install.installed(version=version, manifest=manifest)
    library = Library()
    options, origins = library.check(material, target)
    return library, options, origins


async def dispatch(control, req, window, peer):
    require(
        control.managed
        and control.window
        and window
        and not control.stopping
        and control.demo is not None
        and control.account is None
        and not getattr(control, "parts_busy", False),
        "仅限本机官方模拟管理窗口",
    )
    action = req.get("action")
    require(action in ("list", "install", "rollback"), "不支持此操作")
    write = action != "list"
    fields(
        req,
        "op",
        "version",
        "manifest",
        "action",
        *(("generation", "key", "confirmed") if write else ()),
    )
    require(
        not write
        or (
            req["confirmed"] is True
            and type(req["generation"]) is int
            and type(req["key"]) is str
            and control.demo.can_restart()
        ),
        "仅能在场次结束并核清后切换",
    )
    control.parts_busy = True
    try:
        control.lease.heartbeat()
        revision = control.demo.revision
        target = REVIEW.next(now_ms())
        library, options, origins = await asyncio.wait_for(
            asyncio.to_thread(_load, req["version"], req["manifest"], target), 120
        )
        control.window_request({"_window": window}, peer)
        state = library.snapshot()
        g, current, prior = state
        offer = (window, req["version"], req["manifest"], origins, state, revision)
        if write:
            require(
                not control.stopping
                and control.demo.can_restart()
                and control.demo.revision == revision
                and now_ms() < target
                and req["generation"] == g
                and getattr(control, "module_offer", None) == offer,
                "来源、窗口或场次已变化，请刷新",
            )
            undo = action == "rollback"
            key = req["key"] or None
            require(
                (not undo or key == prior) and (key is None or key in options), "策略已撤销或不兼容"
            )
            library.select(state, options[key] if key else None, rollback=undo)
            g, current, prior = library.snapshot()
        control.module_offer = (
            window,
            req["version"],
            req["manifest"],
            origins,
            (g, current, prior),
            revision,
        )
        return {
            "modules": {
                "generation": g,
                "active": current or "",
                "prior": prior or "",
                "canRollback": g > 0 and (prior is None or prior in options),
                "options": [
                    {
                        "label": x.rule.id + " " + x.rule.version,
                        "choice": x.frozen(DEFAULT),
                        "cash": CASH in x.sizing,
                        "limit": x.rule.maxPositions,
                        "bps": x.rule.targetBps,
                    }
                    for x in options.values()
                ],
            }
        }
    except (ValueError, TypeError, KeyError, RuntimeError, OSError, sqlite3.Error) as exc:
        control.module_offer = None
        if str(exc) in (
            "正式策略目录尚未签发独立模块",
            "模型发行方尚未授权独立策略",
            "没有此模型的唯一模拟授权",
        ):
            raise Rejected(str(exc)) from None
        raise Rejected("目录、原件、授权或场次核验未通过，请刷新") from exc
    finally:
        control.parts_busy = False
