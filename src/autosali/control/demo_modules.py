"""空场安装与回退，网络期间不持有会话锁。"""

import asyncio
import sqlite3

from autosali.abi import flow_install
from autosali.abi.forecast_group import REVIEW
from autosali.demo_three_strategy import CASH
from autosali.okx.demo import DemoError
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
        and control.account is None,
        "仅限本机官方模拟管理窗口",
    )
    require(not getattr(control, "parts_busy", False), "正在核验其他组件，请稍后重新检查")
    action = req.get("action")
    require(action in ("restore", "list", "install", "rollback"), "不支持此操作")
    write = action in ("install", "rollback")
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
            req["confirmed"] is True and type(req["generation"]) is int and type(req["key"]) is str
        ),
        "请重新确认策略选择",
    )
    previous_offer = getattr(control, "module_offer", None)
    control.module_offer = None
    if write:
        control.demo.require_strategy_selection()
    control.parts_busy = True
    try:
        control.lease.heartbeat()
        # 无独立选择时立即恢复双腿，不依赖在线目录。旧库只存模块摘要，
        # 恢复独立选择时自动从签名目录取得对应模型的授权，不改写用户选择。
        if action == "restore":
            generation, active, prior = Library().snapshot()
            if active is None:
                return {
                    "modules": {
                        "generation": generation,
                        "active": "",
                        "prior": prior or "",
                        "canRollback": False,
                        "options": [],
                    }
                }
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
            control.demo.require_strategy_selection()
            require(
                not control.stopping
                and control.demo.revision == revision
                and now_ms() < target
                and req["generation"] == g
                and previous_offer == offer,
                "来源、窗口或场次已变化，请刷新",
            )
            undo = action == "rollback"
            key = req["key"] or None
            require(
                (not undo or key == prior) and (key is None or key in options), "策略已撤销或不兼容"
            )
            library.select(state, options[key] if key else None, rollback=undo)
            g, current, prior = library.snapshot()
        issue = None
        if not write:
            try:
                control.demo.require_strategy_selection()
            except DemoError:
                issue = "有未决回执或未清记录，请先核对"
            except Rejected as exc:
                issue = str(exc)
            if revision != control.demo.revision or control.stopping or now_ms() >= target:
                issue = "来源、窗口或场次已变化，请刷新"
        control.module_offer = (
            None
            if issue
            else (
                window,
                req["version"],
                req["manifest"],
                origins,
                (g, current, prior),
                revision,
            )
        )
        return {
            "modules": {
                "selectionIssue": issue,
                "generation": g,
                "active": current or "",
                "prior": prior or "",
                "canRollback": g > 0 and (prior is None or prior in options),
                "options": [
                    {
                        "label": x.rule.id + " " + x.rule.version,
                        "choice": x.frozen(DEFAULT),
                        **({"explore":x.offer()} if x.exploration else {}),
                        "cash": CASH in x.sizing,
                        "limit": x.bounded.seats if x.bounded else x.rule.maxPositions,
                        "bps": x.rule.targetBps,
                    }
                    for x in options.values()
                ],
            }
        }
    except (ValueError, TypeError, KeyError, RuntimeError, OSError, sqlite3.Error) as exc:
        control.module_offer = None
        if str(exc) in (
            "后台正在处理请求或已关闭，请稍后再试",
            "场次正在收尾或等待复核，请先完成核对",
            "当前场次已启动或尚未结束，请结束后再切换策略",
            "专户状态未核实或已过期，请重新验证模拟账户",
            "尚未确认空仓，请核对专户持仓",
            "尚未确认无挂单和保护单，请核对专户委托",
            "有未决回执或未清记录，请先核对",
            "未确认仅在监测专户，请核对模拟会话状态",
            "来源、窗口或场次已变化，请刷新",
            "策略已撤销或不兼容",
            "选择已改变或无法回退",
            "本机策略原件不符",
            "目录倒退或撤销记录变化",
            "禁止同版本更换模块原件",
            "模拟授权不匹配或已撤销",
            "请先安装 ProvMO 和运行组件",
            "模型版本已变化",
            "正式策略目录尚未签发独立模块",
            "模型发行方尚未授权独立策略",
            "没有此模型的唯一模拟授权",
        ):
            raise Rejected(str(exc)) from None
        if isinstance(exc, TimeoutError):
            raise Rejected("策略检查超时，请检查网络后重试") from None
        if isinstance(exc, sqlite3.Error):
            raise Rejected("无法读写本机策略库，请检查磁盘和目录权限") from None
        raise Rejected("策略目录或模型原件核验失败，请重新检查") from exc
    finally:
        control.parts_busy = False
