"""只读会话账单。仅输出完整的三项 USDT 小计或本地白名单诊断。"""

import re
import time
from decimal import Decimal, localcontext

from .wire import Endpoint, Rejected, check_symbol, number, timestamp

BILL_CHECKS = {
    "bill_window": "begin/end 区间为空或顺序错误",
    "bill_history": "begin 超出近七天可查范围",
    "bill_future": "end 超前服务器校时超过一秒",
    "bill_clock": "server_ms 校时已过期",
    "bill_data": "data 记录结构异常",
    "bill_page": "data 超出每页 100 条",
    "bill_id": "data[].billId 格式异常",
    "bill_conflict": "data[].billId 重复且内容冲突",
    "bill_cursor": "after 翻页游标未向前推进",
    "bill_limit": "after 翻页达到时间或页数上限",
    "bill_currency": "data[].ccy 未核实为 USDT",
    "bill_timestamp": "data[].ts 时间戳格式异常",
    "bill_before": "data[].ts 早于本次查询起点",
    "bill_after": "data[].ts 晚于本次查询截止",
    "bill_kind": "data[].type/subType 组合未识别",
    "bill_product": "data[].instType 未核实为永续",
    "bill_symbol": "data[].instId 未核实为 USDT 永续",
    "bill_transfer": "data[].balChg 转账金额缺失或异常",
    "bill_sign": "data[].balChg 与转账方向冲突",
    "bill_route": "data[].from/to 与转账方向冲突",
    "bill_fee": "data[].fee 交易费缺失或异常",
    "bill_pnl": "data[].pnl 资金费缺失或异常",
    "bill_funding": "data[].pnl 与资金费方向冲突",
    "bill_source": "source 账单来源不匹配",
}
TYPES = ("1", "2", "8")
TRADES = ("1", "2", "3", "4", "5", "6")
SUBTYPES = (*TRADES, "11", "12", "173", "174", "100", "101", "104", "105", "112", "113")


class BillCheck(Rejected):
    def __init__(self, diagnostic, row=None):
        super().__init__(BILL_CHECKS[diagnostic])
        self.diagnostic = diagnostic
        self.bill_type = self.bill_subtype = None
        if row is not None:
            self.bill_type = row.get("type") if row.get("type") in TYPES else "unknown"
            self.bill_subtype = row.get("subType") if row.get("subType") in SUBTYPES else "unknown"


def _pages(reader, begin, end):
    # 保护与回执共用同一个会话线程。限制每轮翻页，未取完不可发布部分总额。
    query = {"ccy": "USDT", "begin": str(begin + 1), "end": str(end), "limit": "100"}
    seen = {}
    deadline = time.monotonic() + 2
    for page in range(12):
        if page and time.monotonic() >= deadline:
            raise BillCheck("bill_limit")
        rows = reader.get(Endpoint.BILLS, **query)
        if len(rows) > 100:
            raise BillCheck("bill_page")
        for row in rows:
            key = row.get("billId")
            if not isinstance(key, str) or not re.fullmatch("[0-9]{1,40}", key):
                raise BillCheck("bill_id", row)
            if key in seen:
                if row != seen[key]:
                    raise BillCheck("bill_conflict", row)
                continue
            seen[key] = row
            yield row
        if len(rows) < 100:
            return
        cursor = rows[-1]["billId"]
        if "after" in query and int(cursor) >= int(query["after"]):
            raise BillCheck("bill_cursor")
        query["after"] = cursor
    raise BillCheck("bill_limit")


def _amount(row, field, diagnostic):
    try:
        return number(row.get(field), signed=True)
    except Rejected:
        raise BillCheck(diagnostic, row) from None


def _item(row, begin, end):
    if row.get("ccy") != "USDT":
        raise BillCheck("bill_currency", row)
    try:
        at = timestamp(row.get("ts"))
    except Rejected:
        raise BillCheck("bill_timestamp", row) from None
    if at <= begin:
        raise BillCheck("bill_before", row)
    if at > end:
        raise BillCheck("bill_after", row)
    kind, sub = row.get("type"), row.get("subType")
    if kind == "1" and sub in ("11", "12"):
        value = _amount(row, "balChg", "bill_transfer")
        if (sub == "11" and value < 0) or (sub == "12" and value > 0):
            raise BillCheck("bill_sign", row)
        origin, destination = ("6", "18") if sub == "11" else ("18", "6")
        if row.get("from", "") not in ("", origin) or row.get("to", "") not in ("", destination):
            raise BillCheck("bill_route", row)
        return "transfers", value
    if kind == "8" and sub in ("173", "174"):
        value = _amount(row, "pnl", "bill_pnl")
        if (sub == "173" and value > 0) or (sub == "174" and value < 0):
            raise BillCheck("bill_funding", row)
        return "funding", value
    if kind == "2" and sub in TRADES:
        if row.get("instType") != "SWAP":
            raise BillCheck("bill_product", row)
        try:
            check_symbol(row.get("instId"))
        except Rejected:
            raise BillCheck("bill_symbol", row) from None
        return "tradingFees", _amount(row, "fee", "bill_fee")
    raise BillCheck("bill_kind", row)


def breakdown(reader, begin, end, *, evidence=None):
    try:
        now = reader.server_ms()
    except Rejected:
        raise BillCheck("bill_clock") from None
    if type(begin) is not int or type(end) is not int or begin <= 0 or end <= begin:
        raise BillCheck("bill_window")
    if begin <= now - 7 * 86_400_000:
        raise BillCheck("bill_history")
    # 会话与签名时钟独立校时。只向过去截短，不能放宽返回行的实际截止时间。
    if end > now + 1000:
        raise BillCheck("bill_future")
    end = min(end, now)
    if begin >= end:
        raise BillCheck("bill_window")
    totals = dict.fromkeys(("transfers", "tradingFees", "funding"), Decimal(0))
    with localcontext() as ctx:
        ctx.prec = 70
        for row in _pages(reader, begin, end):
            key, value = _item(row, begin, end)
            totals[key] += value
            if evidence is not None and key in ("funding", "tradingFees"):
                try:
                    symbol = check_symbol(row.get("instId"))
                except Rejected:
                    evidence["uncertain"] = True
                    continue
                if key == "funding":
                    evidence["funding"].setdefault(symbol, []).append((timestamp(row["ts"]), value))
                else:
                    trades = evidence["trades"].setdefault(symbol, {})
                    trade = row.get("tradeId")
                    if (
                        not isinstance(trade, str)
                        or not re.fullmatch(r"[1-9][0-9]{0,39}", trade)
                        or trade in trades
                    ):
                        evidence["bad"].add(symbol)
                    else:
                        trades[trade] = value
                        if row.get("ordId"):
                            evidence.setdefault("orders", {})[symbol, trade] = row["ordId"]
    return {"through": end, **{k: format(v, "f") for k, v in totals.items()}}
