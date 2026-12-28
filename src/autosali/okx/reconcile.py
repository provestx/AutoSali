"""只读对账。先订阅并缓冲，再查快照。当前没有已认领的模拟仓位，任何敞口都待人工核实。"""

import asyncio
from dataclasses import dataclass, field
from decimal import Decimal

from .account import ALGO_TYPES, AccountCheck, Funds, funds, verify_config
from .wire import Endpoint, Reader, Rejected, number, objects, single
from .ws import login, socket, subscribed, subscriptions


def all_pages(
    reader: Reader, endpoint: Endpoint, id_field: str, *, max_pages: int | None = None, **query: str
) -> list[dict]:
    found = {}
    seen = set()
    while True:
        page = objects(reader.get(endpoint, limit="100", **query))
        for row in page:
            oid = row.get(id_field)
            if not isinstance(oid, str) or not oid.isascii() or not oid.isdecimal():
                if endpoint == Endpoint.ALGOS:
                    raise AccountCheck("algo_algoid")
                raise Rejected("委托或成交标识无效")
            if oid in found and row != found[oid]:
                if endpoint == Endpoint.ALGOS:
                    raise AccountCheck("algo_page")
                raise Rejected("翻页期间委托或成交发生变化")
            found[oid] = row
        if len(page) < 100:
            return list(found.values())
        if max_pages is not None and len(seen) + 1 >= max_pages:
            raise Rejected("历史记录超过本次核对范围，不能视为完整")
        cursor = page[-1][id_field]
        if cursor in seen:
            if endpoint == Endpoint.ALGOS:
                raise AccountCheck("algo_cursor")
            raise Rejected("分页游标重复")
        seen.add(cursor)
        query["after"] = cursor


@dataclass(repr=False)
class Observation:
    balance: Funds
    positions: dict[str, Decimal]
    orders: set[str]
    strategies: set[str]
    trades: dict[tuple[str, str], tuple[str, Decimal, Decimal]]
    at_ms: int


def positions(rows: list) -> dict[str, Decimal]:
    found = {}
    for row in objects(rows):
        pos = number(row.get("pos"), signed=True)
        if not pos:
            continue
        symbol = row.get("instId")
        if (
            not isinstance(symbol, str)
            or not symbol.endswith("-USDT-SWAP")
            or row.get("posSide") != "net"
            or row.get("mgnMode") != "isolated"
            or symbol in found
        ):
            raise Rejected("存在非本策略模式持仓或重复持仓")
        found[symbol] = pos
    return found


def snapshot(reader: Reader, begin: int) -> Observation:
    stamp = reader.server_ms()
    if begin <= 0 or not 0 <= stamp - begin < 3 * 86400000:
        raise Rejected("断线区间超过近期成交接口覆盖，需补历史核查")
    orders = all_pages(reader, Endpoint.ORDERS, "ordId")
    strategies = set()
    for kind in ALGO_TYPES:
        strategies.update(
            row["algoId"] for row in all_pages(reader, Endpoint.ALGOS, "algoId", ordType=kind)
        )
    existing = positions(reader.get(Endpoint.POSITIONS))
    trades = {}
    for row in all_pages(reader, Endpoint.FILLS, "billId", begin=str(begin)):
        key = (row.get("instId"), row.get("tradeId"))
        if not all(isinstance(x, str) and x for x in (*key, row.get("ordId"))):
            raise Rejected("成交标识缺失")
        value = (
            row["ordId"],
            number(row.get("fillSz"), positive=True),
            number(row.get("fillPx"), positive=True),
        )
        if key in trades and trades[key] != value:
            raise Rejected("同一成交标识对应不同数量或价格")
        trades[key] = value
    raw = single(reader.get(Endpoint.BALANCE))
    at = reader.server_ms()
    return Observation(
        funds(raw, at), existing, {r["ordId"] for r in orders}, strategies, trades, at
    )


@dataclass(repr=False)
class Events:
    orders: set[str] = field(default_factory=set)
    trades: set[tuple[str, str]] = field(default_factory=set)
    balances: list[Funds] = field(default_factory=list)
    exposure: bool = False

    def apply(self, event: dict, at_ms: int):
        channel = event["arg"]["channel"]
        rows = objects(event["data"])
        if channel == "account":
            self.balances.append(funds(single(rows), at_ms))
        elif channel == "positions":
            self.exposure |= bool(positions(rows))
        elif channel == "orders":
            for row in rows:
                if not row.get("ordId") or not row.get("instId"):
                    raise Rejected("订单推送缺少标识")
                self.orders.add(row["ordId"])
                if row.get("tradeId"):
                    self.trades.add((row["instId"], row["tradeId"]))
        else:
            raise Rejected("未知账户推送")

    def report(self, view: Observation) -> dict:
        discrepancy = bool(self.trades - view.trades.keys())
        if not self.balances:
            raise Rejected("账户频道缺少快照")
        latest = max(self.balances, key=lambda b: b.updated_ms)
        balance_match = (
            latest.equity == view.balance.equity and latest.available == view.balance.available
        )
        pending = bool(
            discrepancy
            or not balance_match
            or self.exposure
            or view.positions
            or view.orders
            or view.strategies
            or self.orders
            or view.trades
        )
        return {
            "环境": "全球站模拟",
            "只读核对时间": view.at_ms,
            "持仓数": len(view.positions),
            "普通挂单数": len(view.orders),
            "策略挂单数": len(view.strategies),
            "区间成交数": len(view.trades),
            "推送订单数": len(self.orders),
            "推送成交缺少明细": discrepancy,
            "余额匹配": balance_match,
            "待核实": pending,
            "下单": "禁止",
        }


async def reconcile(reader: Reader, begin: int | None = None) -> dict:
    if not reader.keys:
        raise Rejected("未配置模拟凭证")
    anchor = await asyncio.to_thread(reader.sync)
    config = await asyncio.to_thread(reader.get, Endpoint.CONFIG)
    verify_config(single(config), reader.keys.uid, read_only_key=reader.read_only_key)
    stream = Events()
    async with socket("private") as ws:
        await login(ws, reader.keys, reader.server_ms())
        frames = subscribed(ws, subscriptions("private", ()))
        await anext(frames)

        # 整个 REST 查询期间由同一消费者接收消息，断开、缺失快照、错配一律失败。
        async def collect():
            async for data in frames:
                stream.apply(data, reader.server_ms())
                if stream.balances:
                    seen.set()

        seen = asyncio.Event()
        task = asyncio.create_task(collect())
        try:
            view = await asyncio.to_thread(
                snapshot, reader, anchor - 3600000 if begin is None else begin
            )
            async with asyncio.timeout(10):
                while not seen.is_set():
                    if task.done():
                        task.result()
                        raise Rejected("账户频道已中断")
                    await asyncio.wait({task}, timeout=0.05)
            if task.done():
                task.result()
                raise Rejected("账户频道已中断")
            return stream.report(view)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
