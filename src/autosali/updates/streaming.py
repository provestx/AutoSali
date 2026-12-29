"""已安装的月内指标算子。每个合约独有状态，只保留 61 根原始确认线。"""

import math
from collections import deque
from datetime import UTC, datetime

from .payload import require
from .research_replay import MINUTE

GAP = "目标月度指标断档、乱序或迟到，禁止用旧值补齐"


def month_start(t):
    return (
        int(
            datetime.fromtimestamp(t // 1000, UTC)
            .replace(day=1, hour=0, minute=0, second=0)
            .timestamp()
        )
        * 1000
    )


class Average:
    def __init__(self, size, factor):
        self.size = size
        self.factor = factor
        self.seed = []
        self.value = None

    def add(self, x):
        if self.value is None:
            self.seed.append(x)
            if len(self.seed) == self.size:
                self.value = math.fsum(self.seed) / self.size
        else:
            self.value += (x - self.value) * self.factor
        return self.value


class Indicators:
    """与 replay_operators._technical 整月复算使用相同的桶、初值和更新顺序。"""

    def __init__(self):
        self.fast = Average(6, 2 / 7)
        self.slow = Average(13, 2 / 14)
        self.signal = Average(5, 1 / 3)
        self.plus, self.minus, self.span, self.adx = (Average(7, 1 / 7) for _ in range(4))
        self.previous = self.last = self.features = None

    def add(self, hi, low, close):
        prior, self.previous = self.previous, (hi, low, close)
        fast, slow = self.fast.add(close), self.slow.add(close)
        if prior is None:
            return
        rise, fall = hi - prior[0], prior[1] - low
        p = self.plus.add(rise if rise > max(0, fall) else 0)
        m = self.minus.add(fall if fall > max(0, rise) else 0)
        r = self.span.add(max(hi, prior[2]) - min(low, prior[2]))
        if p is None:
            return
        pos, neg = (100 * (p / r), 100 * (m / r)) if r else (0, 0)
        spread = pos - neg
        adx = self.adx.add(100 * (abs(spread) / (pos + neg)) if pos + neg else 0)
        if slow is None:
            return
        macd = fast - slow
        ema = self.signal.add(macd)
        if ema is None:
            return
        hist = macd - ema
        old, self.last = self.last, (macd, hist)
        if old is not None and adx is not None:
            trend = (int(spread > 0) - int(spread < 0)) if adx >= 25 else 0
            self.features = [
                v / close * 10000 for v in (macd, ema, hist, macd - old[0], hist - old[1])
            ] + [pos, neg, adx, spread, trend]


class Prefix:
    def __init__(self, symbol, target):
        self.symbol = symbol
        self.month = month_start(target)
        self.next_open = min(self.month, target - 62 * MINUTE)
        self.bars = deque(maxlen=61)
        self.triple = []
        self.minutes = Indicators()
        self.threes = Indicators()
        self.ready = 0

    def extend(self, symbol, rows):
        require(symbol == self.symbol and rows, GAP)
        for i, row in enumerate(rows):
            start = self.next_open + i * MINUTE
            require(
                row["open_ms"] == start
                and row["confirmed"] is True
                and start + MINUTE <= row["received_ms"] <= row["ready_ms"],
                GAP,
            )
        for row in rows:
            self.bars.append(row)
            self.ready = max(self.ready, row["ready_ms"])
            if self.next_open >= self.month:
                self.minutes.add(row["high"], row["low"], row["close"])
                self.triple.append(row)
                if len(self.triple) == 3:
                    self.threes.add(
                        max(r["high"] for r in self.triple),
                        min(r["low"] for r in self.triple),
                        row["close"],
                    )
                    self.triple.clear()
            self.next_open += MINUTE

    def freeze(self, target):
        require(
            self.month == month_start(target)
            and self.next_open == target - MINUTE
            and self.ready <= target - 10000
            and len(self.bars) == 61,
            GAP,
        )
        return {
            "symbol": self.symbol,
            "month": self.month,
            "end": self.next_open,
            "ready": self.ready,
            "technical": self.minutes.features + self.threes.features
            if self.threes.features
            else [],
        }
