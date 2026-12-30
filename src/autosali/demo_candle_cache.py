"""只缓存匿名已确认原件。按 UTC 月内 300 分钟分块，每币每块只有一个槽。"""

import json
import zlib

from .okx.wire import ORIGIN, Endpoint, check_symbol
from .updates.payload import decode, read, require, sha
from .updates.research_replay import MINUTE

PAGE = 300
MAX_BYTES = 128 * 1024
INVALID = (ValueError, OSError, TypeError, ArithmeticError, KeyError, RecursionError, zlib.error)


class Pages:
    """不保存模型状态、会话或信号。每次重载重新走行情校验并按原顺序计算指标。"""

    def __init__(self, home, symbol, month, specs, listed=None):
        self.listed = listed
        self.hits = self.invalid = self.refetched = self.downloaded = 0
        self.damaged = set()
        self.folder = None
        self.tail = None
        if home is None:
            return
        from .local import private

        try:
            self.folder = private(private(home / "public-1m-v1") / check_symbol(symbol))
            self.key = json.dumps(
                [ORIGIN, Endpoint.CANDLES.value, "1m", symbol, month, specs, listed], sort_keys=True
            ).encode()
        except INVALID:
            self.folder = None

    def read(self, slot, start, limit, now, validate):
        if self.folder is None or self.tail is not None:
            return []
        try:
            data = read(self.folder / str(slot), MAX_BYTES)
            require(data[:64] == sha(self.key + str(start).encode() + data[64:]).encode())
            stream = zlib.decompressobj()
            body = stream.decompress(data[64:], MAX_BYTES)
            require(stream.eof and not stream.unused_data)
            chunks = decode(body)
            require(type(chunks) is list and 0 < len(chunks) <= PAGE)
            bars = []
            cursor = start
            for received, rows in chunks:
                require(type(received) is int and received <= now and type(rows) is list)
                cursor += len(rows) * MINUTE
                require(cursor <= limit and len(rows) > 0)
                bars.extend(validate(rows, cursor, len(rows), received))
            if len(bars) < PAGE:
                self.tail = (cursor, chunks)
            self.hits += 1
            return bars
        except FileNotFoundError:
            return []
        except INVALID:
            if slot not in self.damaged:
                self.damaged.add(slot)
                self.invalid += 1
            return []

    def append(self, slot, start, cursor, received, rows):
        self.downloaded += 1
        if slot in self.damaged:
            self.damaged.remove(slot)
            self.refetched += 1
        if self.folder is None:
            return
        from .updates.manager import atomic

        end = cursor + len(rows) * MINUTE
        chunks = []
        if cursor != start:
            if self.tail is None or self.tail[0] != cursor:
                self.tail = None
                return
            chunks = self.tail[1]
        chunks.append([received, rows])
        self.tail = (end, chunks) if end < start + PAGE * MINUTE else None
        try:
            raw = json.dumps(chunks, separators=(",", ":"), allow_nan=False).encode()
            require(len(raw) <= MAX_BYTES)
            compressed = zlib.compress(raw, 1)
            digest = sha(self.key + str(start).encode() + compressed).encode()
            atomic(self.folder / str(slot), digest + compressed)
        except INVALID:
            # 磁盘不可用仅影响下次启动，不能使坏页通过检查或中断本轮行情。
            pass
