"""确定性小时信号。分位窗口和突破上下界均排除当前 K 线。"""

from bisect import bisect_left, bisect_right, insort
from collections import deque
from dataclasses import dataclass
from decimal import Decimal as D
from statistics import median

from .market import HOUR
from .models import Candle, Side
from .okx.wire import Rejected

ZERO = D(0)
HUNDRED = D(100)
WEIGHTS = (30, 25, 20, 15, 10)


class Distribution:
    """单向滚动样本，按中秩计算历史分位，按最近秩给出风险阈值。"""

    def __init__(self, size: int):
        if size <= 0:
            raise Rejected("历史样本长度无效")
        self.size = size
        self.values = deque()
        self.sorted = []

    def append(self, x: D):
        if len(self.values) == self.size:
            removed = self.values.popleft()
            self.sorted.pop(bisect_left(self.sorted, removed))
        self.values.append(x)
        insort(self.sorted, x)

    def ready(self):
        return len(self.values) == self.size

    def rank(self, x: D) -> D:
        if not self.ready():
            raise Rejected("历史分位样本不足")
        return D(50) * (bisect_left(self.sorted, x) + bisect_right(self.sorted, x)) / self.size

    def quantile(self, thousandths: int) -> D:
        if not self.ready() or not 1 <= thousandths <= 1000:
            raise Rejected("历史阈值不可得")
        return self.sorted[(self.size * thousandths - 1) // 1000]


@dataclass(frozen=True, slots=True)
class Score:
    symbol: str
    at_ms: int
    long: D
    short: D
    close: D
    upper: D
    lower: D
    atr: D
    trend: D

    def signal(self, threshold: int) -> Side | None:
        if threshold not in (70, 75, 80):
            raise Rejected("评分线不在研究网格")
        if self.long >= threshold and self.close > self.upper:
            return Side.LONG
        if self.short >= threshold and self.close < self.lower:
            return Side.SHORT
        return None

    def points(self, side: Side) -> D:
        return self.long if side == Side.LONG else self.short

    def strong(self, side: Side, threshold: int) -> bool:
        return self.trend * side > 1 and self.points(side) >= threshold


class Hourly:
    def __init__(self, symbol: str, atr_period: int = 14, history: int = 168):
        if not 1 <= atr_period <= 60:
            raise Rejected("不支持的 ATR 周期")
        self.symbol = symbol
        self.period = atr_period
        self.history = history
        self.rows = deque(maxlen=168)
        self.returns = deque(maxlen=168)
        self.distributions = [Distribution(history) for _ in WEIGHTS]
        self.fast = self.slow = self.atr = None

    def update(self, c: Candle, market_return: D | None) -> Score | None:
        if (
            c.symbol != self.symbol
            or c.interval_ms != HOUR
            or c.start_ms % HOUR
            or not c.confirmed
            or not 0 < c.low <= min(c.open, c.close) <= max(c.open, c.close) <= c.high
            or c.quote_volume < 0
        ):
            raise Rejected("需要对齐、已确认的有效小时线")
        if self.rows and self.rows[-1].start_ms >= c.start_ms:
            if self.rows[-1] == c:
                return None
            raise Rejected("重复冲突或乱序小时线")
        if self.rows and self.rows[-1].end_ms != c.start_ms:
            self.__init__(self.symbol, self.period, self.history)
        prev = self.rows[-1].close if self.rows else c.open
        if self.rows:
            self.returns.append(c.close / prev - 1)
        tr = max(c.high - c.low, abs(c.high - prev), abs(c.low - prev))
        if self.atr is None:
            self.atr = tr
            self.fast = self.slow = c.close
        else:
            self.atr += (tr - self.atr) / self.period
            self.fast += 2 * (c.close - self.fast) / 21
            self.slow += 2 * (c.close - self.slow) / 61
        result = None
        if len(self.rows) >= 60 and self.atr > 0 and market_return is not None:
            prev24 = list(self.rows)[-24:]
            base = median(x.quote_volume for x in prev24)
            if base > 0:
                trend = (self.fast - self.slow) / self.atr
                r6 = c.close / prev24[-6].close - 1
                r24 = c.close / prev24[0].close - 1
                features = (
                    trend,
                    (r6 + r24) / 2,
                    c.quote_volume / base,
                    self.atr / c.close,
                    r24 - market_return,
                )
                if self.distributions[0].ready():
                    ranks = [
                        window.rank(x)
                        for window, x in zip(self.distributions, features, strict=True)
                    ]
                    ranks[3] = HUNDRED - abs(2 * ranks[3] - HUNDRED)
                    other = [HUNDRED - v if j in (0, 1, 4) else v for j, v in enumerate(ranks)]

                    def points(arr):
                        return sum(v * w for v, w in zip(arr, WEIGHTS, strict=True)) / 100

                    result = Score(
                        self.symbol,
                        c.end_ms,
                        points(ranks),
                        points(other),
                        c.close,
                        max(x.high for x in prev24),
                        min(x.low for x in prev24),
                        self.atr,
                        trend,
                    )
                for window, x in zip(self.distributions, features, strict=True):
                    window.append(x)
            else:
                self.distributions = [Distribution(self.history) for _ in WEIGHTS]
        elif len(self.rows) >= 60:
            self.distributions = [Distribution(self.history) for _ in WEIGHTS]
        self.rows.append(c)
        return result


def target(scores: list[Score], qualified: set[str]) -> int:
    """普通震荡时只调整新仓数量上限，不生成强制退出。"""
    if not scores:
        return 0
    count = sum(abs(x.trend) > 1 for x in scores)
    max_slots = 5 if count * 10 >= len(scores) * 6 else 3 if count * 10 >= len(scores) * 3 else 1
    return min(len(qualified), max_slots)


def correlation(first: tuple[D, ...], second: tuple[D, ...], length: int) -> D:
    if length not in (72, 168) or min(len(first), len(second)) < length:
        raise Rejected("相关性窗口缺失")
    x, y = first[-length:], second[-length:]
    mx, my = sum(x) / length, sum(y) / length
    dx = [v - mx for v in x]
    dy = [v - my for v in y]
    scale = sum(n * n for n in dx) * sum(n * n for n in dy)
    if not scale:
        raise Rejected("零方差无法核实相关性")
    return max(D(-1), min(D(1), sum(a * b for a, b in zip(dx, dy, strict=True)) / scale.sqrt()))


@dataclass(frozen=True, slots=True)
class Candidate:
    symbol: str
    side: Side
    score: D
    spread: D


def next_candidate(
    candidates: list[Candidate],
    held: dict[str, Side],
    returns: dict[str, tuple[D, ...]],
    *,
    length: int,
    penalty: int,
) -> Candidate:
    if not candidates or penalty not in (10, 20):
        raise Rejected("缺少候选或相关性惩罚无效")

    def key(x: Candidate):
        if x.symbol in held or x.spread < 0:
            raise Rejected("排序包含重复持仓或无效价差")
        highest = ZERO
        for symbol, side in held.items():
            if symbol not in returns or x.symbol not in returns:
                raise Rejected("持仓或候选收益序列缺失")
            rho = correlation(returns[x.symbol], returns[symbol], length) * side * x.side
            highest = max(highest, rho)
        return penalty * highest - x.score, x.spread, x.symbol

    return min(candidates, key=key)
