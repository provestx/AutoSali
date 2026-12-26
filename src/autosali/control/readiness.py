"""仅呈现来源可追溯的检查结果。公开观察和离线演练不能替代模拟成交证据。"""

from autosali.market import HOUR
from autosali.observer import REFRESH, targets
from autosali.okx.wire import Rejected


def latest(conn, category):
    row = conn.execute(
        "SELECT payload FROM snapshots WHERE category=%s ORDER BY id DESC LIMIT 1",
        (category,),
    ).fetchone()
    return row[0] if row else None


def live_ranks(data, summary, board):
    if not data["marketOnline"] or not summary or not board:
        return None
    try:
        selected = summary["观察时刻"]
        if not (
            0 <= data["at"] - selected < REFRESH
            and board["selectedAt"] == selected
            and data["at"] // HOUR * HOUR == board["closeAt"]
            and data["marketAt"] >= selected
            and set(targets(summary)) == set(data["marks"])
            and len(board["ranks"]) == 30
            and {r["symbol"] for r in board["ranks"]} == set(summary["公开观察名单"])
        ):
            return None
    except (Rejected, KeyError, TypeError):
        return None
    return board


def readiness(data, account_note):
    checks = []

    def check(name, passed, ok, blocked):
        checks.append({"name": name, "passed": bool(passed), "detail": ok if passed else blocked})

    check(
        "公开行情",
        data["marketOnline"],
        f"{len(data['marks'])} 个标记价 · 频道及窗口齐备",
        "等待标记价、五档盘口与两种周期补齐",
    )
    check(
        "小时观察",
        data["board"],
        "30 个合约 · 已确认收盘",
        "等待完整名单、公告核对和连续 240 根小时线",
    )
    account = data["account"]
    check(
        "模拟专户", account and data["accountVerified"], "身份、模式与逐仓交集已核实", account_note
    )
    check(
        "私有对账",
        account and not account["pendingReview"] and account.get("reconciled") is True,
        "本轮 REST 和私有推送已匹配",
        "持仓、挂单、成交或账户推送尚待核实",
    )
    drill = data["drill"]
    check(
        "离线发单演练",
        drill and drill["complete"],
        "双向部分成交、止损及只减仓已复核",
        "请在风险与演练页运行双向检查",
    )
    check("交易所模拟成交", False, "", "尚无模拟盘 IOC 与保护单连续性实测")
    check("参数与实盘授权", False, "", "风控参数、独立验证和实盘授权尚未完成")
    return checks
