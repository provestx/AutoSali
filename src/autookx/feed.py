"""独立行情服务。持续接收标记价、五档盘口和 K 线，断开时冻结就绪状态。"""

import asyncio
import time
from collections import Counter
from contextlib import suppress
from dataclasses import dataclass, field

import httpx
from websockets.exceptions import WebSocketException

from .collector import DownloadReader, Pacer, backfill
from .market import BARS, Book, Mark, candle, decode_book, mark
from .okx.wire import Rejected, now_ms
from .okx.ws import MARKET_CHANNELS, socket, subscribed, subscriptions
from .store import MarketStore, database


@dataclass
class Feed:
    store: MarketStore
    symbols: tuple[str, ...]
    connected: set[str] = field(default_factory=set)
    generations: Counter = field(default_factory=Counter)
    counts: Counter = field(default_factory=Counter)
    books: dict[str, Book] = field(default_factory=dict)
    marks: dict[str, Mark] = field(default_factory=dict)
    repaired: int = 0
    missing: int | None = None
    faults: int = 0
    closed: int = 0
    written: int = 0
    last_seen: dict[tuple[str, str], int] = field(default_factory=dict)

    def reset(self, service: str) -> None:
        self.connected.discard(service)
        if service == "business":
            self.missing = None
        if service == "public":
            self.marks.clear()
            self.books.clear()
        self.last_seen = {
            k: t for k, t in self.last_seen.items() if k[0] not in MARKET_CHANNELS[service]
        }

    async def handle(self, event: dict, received: int):
        channel = event["arg"]["channel"]
        symbol = event["arg"]["instId"]
        if symbol not in self.symbols or not event["data"]:
            raise Rejected("无效行情推送")
        for row in event["data"]:
            if channel in ("mark-price", "books5"):
                if not isinstance(row, dict) or row.get("instId", symbol) != symbol:
                    raise Rejected("行情合约与订阅不符")
                if channel == "mark-price":
                    cache = self.marks
                    value = mark(row, symbol)
                else:
                    cache = self.books
                    value = decode_book(row, symbol)
                if value.at_ms > received + 30_000:
                    raise Rejected("行情时间超前")
                if symbol in cache and cache[symbol].at_ms > value.at_ms:
                    continue
                cache[symbol] = value
            elif channel in ("candle1H", "candle5m"):
                bar = candle(row, symbol, BARS[channel[6:]])
                if bar.start_ms > received:
                    raise Rejected("K 线尚未开始")
                if bar.confirmed:
                    self.written += await asyncio.to_thread(
                        self.store.write, [bar], "trade", received
                    )
                    self.closed += 1
            else:
                raise Rejected("未知行情频道")
            self.counts[channel] += 1
            self.last_seen[channel, symbol] = received

    def summary(self) -> dict:
        stamp = now_ms()
        # 仅用于只读诊断，绝非允许承担风险的数据时效门槛。盘口和成交频道可因没有变化而安静。
        stale = sorted(
            s
            for s in self.symbols
            if s in self.marks
            and (
                not 0 <= stamp - self.last_seen.get(("mark-price", s), 0) < 30000
                or not -30000 < stamp - self.marks[s].at_ms < 30000
            )
        )
        age = {
            service: {
                s: stamp - self.last_seen[service, s]
                for s in self.symbols
                if (service, s) in self.last_seen
            }
            for channels in MARKET_CHANNELS.values()
            for service in channels
        }
        missing = [
            f"{s}/{ch}"
            for s in self.symbols
            for group in MARKET_CHANNELS.values()
            for ch in group
            if (ch, s) not in self.last_seen
        ]
        return {
            "时间毫秒": stamp,
            "标记价停更": stale,
            "频道距离最近推送毫秒": age,
            "合约": list(self.symbols),
            "当前已订阅": sorted(self.connected),
            "连接轮次": dict(self.generations),
            "收到推送": dict(self.counts),
            "本轮未收到": missing,
            "已收盘推送": self.closed,
            "推送新增": self.written,
            "历史补入": self.repaired,
            "窗口缺口": self.missing,
            "故障次数": self.faults,
            "标记价": {k: str(v.price) for k, v in sorted(self.marks.items())},
            "行情检查": (
                "已收到全部频道"
                if not missing
                and not stale
                and self.missing == 0
                and self.connected == set(MARKET_CHANNELS)
                else "待核实"
            ),
            "下单": "禁止",
        }


async def consume(feed: Feed, service: str, repair: asyncio.Event, *, connect=socket):
    delay = 1
    args = subscriptions(service, feed.symbols)
    while True:
        feed.reset(service)
        try:
            async with connect(service) as ws:
                async for event in subscribed(ws, args):
                    if event is None:
                        feed.connected.add(service)
                        feed.generations[service] += 1
                        if service == "business":
                            repair.set()
                        await asyncio.to_thread(feed.store.event, service, "订阅完成", "仅接收行情")
                        continue
                    await feed.handle(event, now_ms())
                    delay = 1
        except (
            OSError,
            WebSocketException,
            ValueError,
            KeyError,
            TypeError,
            ArithmeticError,
        ) as exc:
            feed.reset(service)
            feed.faults += 1
            await asyncio.to_thread(feed.store.event, service, "断开，冻结新增", type(exc).__name__)
            await asyncio.sleep(delay)
            delay = min(30, delay * 2)


def repair_windows(dsn: str, symbols: tuple[str, ...], lookback: int):
    with database(dsn) as conn, httpx.Client(timeout=10) as http:
        reader = DownloadReader(http, Pacer())
        stamp = reader.sync()
        store = MarketStore(conn)
        inserted = missing = 0
        for name in symbols:
            for bar, interval in BARS.items():
                end = stamp // interval * interval
                start = end - lookback * interval
                last = conn.execute(
                    """SELECT max(start_ms) FROM bars WHERE symbol=%s AND
                     kind='trade' AND interval_ms=%s AND start_ms<%s""",
                    (name, interval, end),
                ).fetchone()[0]
                if last:
                    start = min(last + interval, start)
                result = backfill(reader, store, name, bar, start, end)
                inserted += result.inserted
                missing += result.missing
                if result.outcome not in ("完整", "数据缺失"):
                    raise Rejected("行情窗口回补失败")
        return inserted, missing


async def maintain(feed: Feed, dsn: str, signal: asyncio.Event, lookback: int):
    while True:
        with suppress(TimeoutError):
            await asyncio.wait_for(signal.wait(), 60)
        signal.clear()
        if "business" not in feed.connected:
            continue
        generation = feed.generations["business"]
        try:
            n, missing = await asyncio.to_thread(repair_windows, dsn, feed.symbols, lookback)
            feed.repaired += n
            if generation == feed.generations["business"] and "business" in feed.connected:
                feed.missing = missing
            if missing:
                await asyncio.to_thread(feed.store.event, "business", "窗口缺失", str(missing))
        except (httpx.HTTPError, ValueError, ArithmeticError) as exc:
            feed.missing = None
            feed.faults += 1
            await asyncio.to_thread(feed.store.event, "business", "回补异常", type(exc).__name__)


async def watch(dsn: str, symbols: tuple[str, ...], seconds: int, lookback: int = 72) -> dict:
    if seconds < 0 or lookback < 1 or not symbols or len(symbols) > 36:
        raise Rejected("单次订阅需 1 至 36 个合约，观察时长非负")
    subs = tuple(sorted(set(symbols)))
    for service in MARKET_CHANNELS:
        subscriptions(service, subs)
    with database(dsn) as db:
        store = MarketStore(db)
        feed = Feed(store, subs)
        signal = asyncio.Event()
        end = time.monotonic() + seconds if seconds else None
        tasks = [asyncio.create_task(consume(feed, s, signal)) for s in MARKET_CHANNELS]
        tasks.append(asyncio.create_task(maintain(feed, dsn, signal, lookback)))
        try:
            while end is None or time.monotonic() < end:
                interval = 10 if end is None else min(10, max(0, end - time.monotonic()))
                done, _ = await asyncio.wait(
                    tasks, timeout=interval, return_when=asyncio.FIRST_COMPLETED
                )
                for task in done:
                    task.result()
                    raise Rejected("行情任务意外停止")
                snapshot = feed.summary()
                await asyncio.to_thread(store.snapshot, now_ms(), "行情心跳", snapshot)
            return feed.summary()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            store.event("market", "已停止", "只读行情服务退出")
