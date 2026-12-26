"""动态公开观察名单和已收盘小时评分。输出仅供管理端观察，不能转成交易指令。"""

import asyncio
from statistics import median

import httpx
import psycopg

from .feed import watch
from .market import HOUR
from .okx.wire import Rejected, check_symbol, now_ms
from .ops import Lease
from .store import MarketStore, database
from .strategy import Hourly
from .survey import SCORE_HISTORY, survey

HISTORY = SCORE_HISTORY
REFRESH = 6 * HOUR
BTC = "BTC-USDT-SWAP"


def rank_closed(store: MarketStore, symbols: list[str], end: int) -> list[dict]:
    if end % HOUR or len(symbols) != 30 or len(set(symbols)) != 30:
        raise Rejected("无法确定完整的小时观察名单")
    start = end - HISTORY * HOUR
    candles = {}
    for symbol in symbols:
        rows = store.read(check_symbol(symbol), "trade", HOUR, start, end)
        if len(rows) != HISTORY or any(
            not c.confirmed or c.start_ms != start + i * HOUR for i, c in enumerate(rows)
        ):
            raise Rejected("小时收盘数据不连续")
        candles[symbol] = rows
    engines = {name: Hourly(name) for name in symbols}
    result = []
    for i in range(HISTORY):
        relative = (
            median(rows[i].close / rows[i - 24].close - 1 for rows in candles.values())
            if i >= 24
            else None
        )
        for symbol, engine in engines.items():
            score = engine.update(candles[symbol][i], relative)
            if i != HISTORY - 1:
                continue
            if not score or score.at_ms != end:
                raise Rejected("评分窗口不足")
            result.append(
                {
                    "symbol": symbol,
                    "long": float(score.long),
                    "short": float(score.short),
                    "close": format(score.close, "f"),
                    "side": int(score.signal(75) or 0),
                }
            )
    return sorted(result, key=lambda r: (-max(r["long"], r["short"]), r["symbol"]))


def targets(summary):
    names = summary["公开观察名单"]
    if summary["待复核公告"] or len(names) != 30 or len(set(names)) != 30:
        raise Rejected("观察名单不完整或公告待核实")
    return tuple(dict.fromkeys([BTC, *(check_symbol(x) for x in names)]))


def publish(dsn, summary, end):
    with database(dsn) as conn:
        store = MarketStore(conn)
        rows = rank_closed(store, summary["公开观察名单"], end)
        store.snapshot(
            now_ms(), "小时观察", {"closeAt": end, "selectedAt": summary["观察时刻"], "ranks": rows}
        )


async def cycle(dsn, summary, seconds):
    names = targets(summary)
    task = asyncio.create_task(watch(dsn, names, seconds, HISTORY))
    previous = None
    try:
        while not task.done():
            end = now_ms() // HOUR * HOUR
            if end != previous:
                try:
                    await asyncio.to_thread(publish, dsn, summary, end)
                    previous = end
                except Rejected:
                    # 回补与实时订阅并行，未齐时不推断信号。
                    pass
            await asyncio.wait({task}, timeout=10)
        return task.result()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def observe(dsn: str):
    with database(dsn) as db, Lease(db, "offline-public-observer") as lease:
        store = MarketStore(db)
        while True:
            lease.heartbeat()
            store.event("market", "更新名单", "公开巡检中，暂停实时评分")
            try:
                summary = await asyncio.to_thread(survey, dsn, keys=None, scoring=True)
                lease.heartbeat()
                await cycle(dsn, summary, REFRESH // 1000)
            except (
                ValueError,
                TypeError,
                KeyError,
                ArithmeticError,
                OSError,
                httpx.HTTPError,
                psycopg.Error,
            ) as exc:
                store.event("market", "巡检未完成，稍后重试", type(exc).__name__)
                await asyncio.sleep(60)
