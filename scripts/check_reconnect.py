"""只读网络演练。在五分钟收盘前主动关闭业务 WebSocket，收盘后重订并回补。"""

import asyncio
import json
import sys
from contextlib import asynccontextmanager

import psycopg

from autosali.feed import Feed, consume, maintain
from autosali.market import FIVE
from autosali.okx.wire import Rejected, check_environment, now_ms
from autosali.okx.ws import socket
from autosali.settings import setting
from autosali.store import MarketStore, database

SYMBOLS = ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP")


async def exercise(dsn: str):
    check_environment()
    with psycopg.connect(dsn) as check:
        if not check.info.dbname.endswith("_test"):
            raise Rejected("断线演练只允许独立测试库")
    now = now_ms()
    edge = (now // FIVE + 1) * FIVE
    if edge - now < 35000:
        edge += FIVE
    signal = asyncio.Event()
    streams = {}
    attempts = 0

    @asynccontextmanager
    async def connect(service):
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            await asyncio.sleep(max(0, (edge + 8000 - now_ms()) / 1000))
        async with socket(service) as ws:
            streams[service] = ws
            yield ws

    with database(dsn) as db:
        feed = Feed(MarketStore(db), SYMBOLS)
        services = [
            asyncio.create_task(consume(feed, "business", signal, connect=connect)),
            asyncio.create_task(consume(feed, "public", signal)),
            asyncio.create_task(maintain(feed, dsn, signal, 12)),
        ]
        try:
            print("已开始，只读中断目标 UTC 毫秒", edge, flush=True, file=sys.stderr)
            async with asyncio.timeout((edge - now) / 1000 + 70):
                await asyncio.sleep(max(0, (edge - 7000 - now_ms()) / 1000))
                if (
                    feed.missing != 0
                    or feed.generations["business"] != 1
                    or "public" not in feed.connected
                    or feed.faults
                ):
                    raise Rejected("演练开始前未就绪")
                previous = feed.repaired
                num = feed.counts["mark-price"]
                disconnected = now_ms()
                await streams["business"].close(code=1000)
                while "business" in feed.connected:
                    await asyncio.sleep(0.1)
                if feed.summary()["行情检查"] != "待核实" or feed.missing is not None:
                    raise Rejected("断线期间未清除就绪状态")
                while feed.generations["business"] < 2 or feed.missing != 0:
                    await asyncio.sleep(0.2)
                fixed = now_ms()
                records = list(
                    db.execute(
                        """SELECT symbol,count(*) FROM bars WHERE
                    symbol=ANY(%s) AND kind='trade' AND interval_ms=%s AND start_ms=%s GROUP BY symbol
                    ORDER BY symbol""",
                        (list(SYMBOLS), FIVE, edge - FIVE),
                    )
                )
                if (
                    records != [(s, 1) for s in sorted(SYMBOLS)]
                    or feed.counts["mark-price"] <= num
                    or feed.generations["public"] != 1
                    or feed.faults != 1
                    or not disconnected < edge < fixed
                ):
                    raise Rejected("窗口不完整、重复或独立行情连接异常")
                return {
                    "类别": "模拟站公开只读，主动中断本机业务连接",
                    "断开毫秒": disconnected,
                    "收盘毫秒": edge,
                    "完成补缺毫秒": fixed,
                    "重订轮次": dict(feed.generations),
                    "受控故障数": feed.faults,
                    "断线就绪": "待核实",
                    "独立标记价新增": feed.counts["mark-price"] - num,
                    "重连后历史新增": feed.repaired - previous,
                    "收盘入库数量": dict(records),
                    "剩余缺口": feed.missing,
                    "账户与订单": "未接入",
                }
        finally:
            for task in services:
                task.cancel()
            await asyncio.gather(*services, return_exceptions=True)


if __name__ == "__main__":
    print(json.dumps(asyncio.run(exercise(setting("AUTOSALI_TEST_DSN", ""))), ensure_ascii=False))
