"""只读证据汇总。任何检查结果都不产生交易权限。"""

import asyncio
from decimal import DecimalException

import httpx
import psycopg
from websockets.exceptions import WebSocketException

from .feed import watch
from .okx.reconcile import reconcile
from .okx.wire import DemoKeys, Reader, Rejected, now_ms
from .store import MarketStore, database
from .survey import survey

ERRORS = (
    ValueError,
    TypeError,
    KeyError,
    OSError,
    DecimalException,
    httpx.HTTPError,
    psycopg.Error,
    WebSocketException,
)


def audit(dsn: str, *, keys: DemoKeys | None, seconds: int) -> dict:
    if seconds < 1:
        raise Rejected("验收观察时长须为正秒数")
    result = {
        "开始时间": now_ms(),
        "环境": "全球站模拟",
        "下单": "禁止",
        "专户核对": "未配置",
        "行情检查": "未执行",
        "观察数量": 0,
    }
    issues = []
    if not keys:
        issues.append("缺少模拟专户身份与权限证据")
    try:
        report = survey(dsn, keys=keys)
        names = report["模拟专户观察名单" if keys else "公开观察名单"]
        result["观察数量"] = len(names)
        result["公告待复核数"] = report["待复核公告"]
        result["公告条数"] = report.get("公告条数")
        result["隔离合约"] = report.get("隔离合约", [])
        if report["待复核公告"]:
            issues.append("公告适用范围仍须人工复核")
        if report.get("持仓或挂单待核对"):
            issues.append("初次快照存在待核实仓位或挂单")
        if len(names) != 30 or len(set(names)) != 30:
            issues.append("合约观察名单不足或重复")
    except ERRORS as exc:
        names = []
        issues.append("名单巡检失败（" + type(exc).__name__ + "）")
    if names:
        try:
            targets = tuple(dict.fromkeys(["BTC-USDT-SWAP", *names]))
            feed = asyncio.run(watch(dsn, targets, seconds, 168))
            result["行情检查"] = feed["行情检查"]
            result["标记价合约数"] = len(feed["标记价"])
            result["未收到频道数"] = len(feed["本轮未收到"])
            result["窗口缺口"] = feed["窗口缺口"]
            result["连接故障数"] = feed["故障次数"]
            if (
                feed["行情检查"] != "已收到全部频道"
                or feed["故障次数"]
                or feed["窗口缺口"] != 0
                or set(feed["标记价"]) != set(targets)
            ):
                issues.append("行情到达、连续性或连接状态未通过")
        except ERRORS as exc:
            issues.append("行情检查失败（" + type(exc).__name__ + "）")
    if keys:
        try:
            with httpx.Client(timeout=10) as http:
                review = asyncio.run(reconcile(Reader(http, keys)))
            result["专户核对"] = "待核实" if review["待核实"] else "只读快照匹配"
            if review["待核实"]:
                issues.append("模拟专户余额、持仓、委托或成交须核实")
        except ERRORS as exc:
            result["专户核对"] = "未通过"
            issues.append("模拟专户对账失败（" + type(exc).__name__ + "）")
    result["完成时间"] = now_ms()
    result["未解决"] = issues
    result["只读检查"] = "待核实" if issues else "本次只读检查通过"
    with database(dsn) as conn:
        MarketStore(conn).snapshot(result["完成时间"], "只读验收", result)
    return result
