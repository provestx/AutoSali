"""共用行情解码。保持成交 K 线与标记价格独立，禁止未收盘数据进入策略。"""

import itertools
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from .models import Candle
from .okx.wire import Endpoint, Reader, Rejected, check_symbol, number, objects, single, timestamp

HOUR = 3_600_000
FIVE = 300_000
DAY = 24 * HOUR
BARS = {"1H": HOUR, "5m": FIVE}
PriceKind = Literal["trade", "mark"]


def candle(row: list, symbol: str, interval: int, kind: PriceKind = "trade") -> Candle:
    check_symbol(symbol)
    if interval not in BARS.values() or kind not in ("trade", "mark"):
        raise Rejected("K 线周期或来源无效")
    if (
        not isinstance(row, list)
        or len(row) != (9 if kind == "trade" else 6)
        or row[-1] not in ("0", "1")
    ):
        raise Rejected("K 线字段异常")
    ts = timestamp(row[0])
    o, h, low, c = (number(x, positive=True) for x in row[1:5])
    if ts % interval or min(o, c) < low or max(o, c) > h:
        raise Rejected("K 线时间或价格无效")
    vol = Decimal(0)
    if kind == "trade":
        _, _, vol = (number(x) for x in row[5:8])
    return Candle(symbol, ts, interval, o, h, low, c, vol, row[-1] == "1")


def window(symbol: str, interval: int, start: int, end: int) -> None:
    check_symbol(symbol)
    if interval not in BARS.values() or not (0 < start < end) or start % interval or end % interval:
        raise Rejected("时间区间须左闭右开且按周期对齐")


def pages(
    reader: Reader, symbol: str, bar: str, start: int, end: int, kind: PriceKind = "trade"
) -> Iterator[list[Candle]]:
    """按开盘时间倒序翻页。停止于请求左边界，只产出已确认行。缺口由调用方核对。"""
    interval = BARS[bar]
    window(symbol, interval, start, end)
    ep = Endpoint.CANDLES if kind == "trade" else Endpoint.MARK_HISTORY
    cursor = end
    while cursor > start:
        rows = reader.get(ep, instId=symbol, bar=bar, after=str(cursor), limit="300")
        if not rows:
            break
        found = {}
        for row in rows:
            item = candle(row, symbol, interval, kind)
            if item.start_ms >= cursor:
                raise Rejected("历史翻页越界或无进展")
            if item.start_ms in found and found[item.start_ms] != item:
                raise Rejected("同一时点返回冲突 K 线")
            found[item.start_ms] = item
        cursor = min(found)
        batch = [found[t] for t in sorted(found) if t >= start and found[t].confirmed]
        if batch:
            yield batch


def gaps(times: Iterable[int], start: int, end: int, interval: int) -> list[tuple[int, int]]:
    """输入为升序、已确认开盘时间，返回所有缺口，含首尾。"""
    cursor = start
    result = []
    for t in times:
        if t < cursor or t >= end or (t - start) % interval:
            raise Rejected("历史时间错序或重复")
        if t > cursor:
            result.append((cursor, t))
        cursor = t + interval
    if cursor < end:
        result.append((cursor, end))
    return result


@dataclass(frozen=True, slots=True)
class Book:
    symbol: str
    at_ms: int
    bids: tuple[tuple[Decimal, Decimal], ...]
    asks: tuple[tuple[Decimal, Decimal], ...]

    @property
    def spread(self) -> Decimal:
        a, b = self.asks[0][0], self.bids[0][0]
        return 2 * (a - b) / (a + b)

    def depth(self, face: Decimal) -> Decimal:
        return min(sum(p * q * face for p, q in levels) for levels in (self.bids, self.asks))


def decode_book(row: dict, symbol: str) -> Book:
    def levels(key: str):
        rows = row.get(key)
        if (
            not isinstance(rows, list)
            or not rows
            or any(not isinstance(r, list) or len(r) != 4 for r in rows)
        ):
            raise Rejected("盘口层级无效")
        result = tuple((number(r[0], positive=True), number(r[1], positive=True)) for r in rows)
        direction = 1 if key == "asks" else -1
        if any((b[0] - a[0]) * direction <= 0 for a, b in itertools.pairwise(result)):
            raise Rejected("盘口错序或重复")
        return result

    book = Book(check_symbol(symbol), timestamp(row.get("ts")), levels("bids"), levels("asks"))
    if book.asks[0][0] <= book.bids[0][0]:
        raise Rejected("盘口倒挂或锁定")
    return book


def order_book(reader: Reader, symbol: str) -> Book:
    row = single(reader.get(Endpoint.BOOK, instId=check_symbol(symbol), sz="5"))
    return decode_book(row, symbol)


@dataclass(frozen=True, slots=True)
class Mark:
    symbol: str
    price: Decimal
    at_ms: int


def mark(row: dict, symbol: str) -> Mark:
    if row.get("instId") != check_symbol(symbol) or row.get("instType") != "SWAP":
        raise Rejected("标记价格合约不匹配")
    return Mark(symbol, number(row.get("markPx"), positive=True), timestamp(row.get("ts")))


def funding(reader: Reader, symbol: str, start: int, end: int) -> dict[int, Decimal]:
    check_symbol(symbol)
    cursor = end
    result = {}
    while cursor > start:
        rows = objects(reader.get(Endpoint.FUNDING, instId=symbol, after=str(cursor), limit="400"))
        if not rows:
            break
        times = set()
        for row in rows:
            t = timestamp(row.get("fundingTime"))
            if (
                row.get("instId") != symbol
                or row.get("instType") != "SWAP"
                or t >= cursor
                or t in times
            ):
                raise Rejected("资金费记录错配")
            times.add(t)
            if t >= start:
                result[t] = number(row.get("realizedRate"), signed=True)
        cursor = min(times)
    return result
