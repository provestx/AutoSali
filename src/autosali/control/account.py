"""可选的模拟专户只读视图。私有数据只驻内存，仅经本机套接字返回。"""

import asyncio
from decimal import DecimalException

import httpx
from websockets.exceptions import WebSocketException

from autosali.okx.account import ALGO_TYPES, preflight
from autosali.okx.reconcile import all_pages, positions, reconcile
from autosali.okx.wire import (
    DemoKeys,
    Endpoint,
    Reader,
    Rejected,
    check_symbol,
    now_ms,
    number,
    objects,
)


def active_orders(reader: Reader) -> list[dict]:
    items = []

    def append(row: dict, algo: bool):
        if (
            row.get("instType") != "SWAP"
            or row.get("tdMode") != "isolated"
            or row.get("posSide") != "net"
            or row.get("side") not in ("buy", "sell")
        ):
            raise Rejected("专户存在不属于逐仓净持仓模式的挂单")
        if algo and row.get("closeFraction") == "1":
            quantity = "全平待核实"
        else:
            left = number(row.get("sz"), positive=True)
            if not algo:
                left -= number(row.get("accFillSz"))
            if left < 0:
                raise Rejected("挂单数量不符")
            quantity = format(left, "f")
        items.append(
            {
                "symbol": check_symbol(row.get("instId")),
                "qty": quantity,
                "side": "买" if row["side"] == "buy" else "卖",
                "kind": "策略" if algo else "普通",
                "reduce": row.get("reduceOnly") == "true",
            }
        )

    for row in all_pages(reader, Endpoint.ORDERS, "ordId"):
        append(row, False)
    for kind in ALGO_TYPES:
        for row in all_pages(reader, Endpoint.ALGOS, "algoId", ordType=kind):
            append(row, True)
    return items


def read_account(reader: Reader) -> dict:
    result = preflight(reader)
    current = objects(reader.get(Endpoint.POSITIONS))
    net = positions(current)
    actual = []
    for row in current:
        if number(row.get("pos"), signed=True) == 0:
            continue
        symbol = check_symbol(row.get("instId"))
        if row.get("instType") != "SWAP":
            raise Rejected("专户存在非永续仓位")
        actual.append(
            {
                "symbol": symbol,
                "net": format(net[symbol], "f"),
                "average": format(number(row.get("avgPx"), positive=True), "f"),
            }
        )
    orders = active_orders(reader)
    reader.server_ms()
    return {
        "mode": "demo-readonly",
        "receivedAt": now_ms(),
        "balanceAt": result.funds.updated_ms,
        "equity": format(result.funds.equity, "f"),
        "available": format(result.funds.available, "f"),
        "instruments": len(result.catalog.products),
        "positions": actual,
        "orders": orders,
        "pendingReview": bool(orders or actual or result.pending_review),
    }


class AccountView:
    def __init__(self, keys: DemoKeys):
        self.keys = keys
        self.note = "正在读取模拟专户并核对推送"
        self.latest = None

    def public_view(self):
        if self.latest and 0 <= now_ms() - self.latest["receivedAt"] < 30000:
            return self.latest
        return None

    def refresh(self):
        with httpx.Client(timeout=8) as http:
            reader = Reader(http, self.keys, read_only_key=True)
            view = read_account(reader)
            proof = asyncio.run(reconcile(reader))
            view["reconciled"] = proof["余额匹配"] and not proof["待核实"]
            view["pendingReview"] |= not view["reconciled"]
            return view

    async def run(self):
        while True:
            try:
                self.latest = await asyncio.to_thread(self.refresh)
                self.note = "账户快照过期，等待新一轮核对"
            except Rejected as exc:
                self.latest = None
                self.note = str(exc)
            except (
                httpx.HTTPError,
                WebSocketException,
                OSError,
                ValueError,
                AttributeError,
                KeyError,
                TypeError,
                DecimalException,
            ):
                self.latest = None
                self.note = "专户读取失败，请核实网络、时钟和密钥权限"
            await asyncio.sleep(15)
