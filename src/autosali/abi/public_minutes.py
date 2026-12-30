"""匿名 OKX USDT 线性永续 1m 成交线。只处理已取得的原始行，不读取账户或网络。

https://www.okx.com/docs-v5/en/#order-book-trading-market-data-get-candlesticks-history
history-candles 的 ts 是开盘时刻，vol、volCcy、volCcyQuote 依次是张、标的币和 USDT。
原始行没有合约字段，调用方必须把本页请求的 instId 与同次回包的校准时钟一起传入。
"""

import re
from dataclasses import dataclass
from decimal import Context, Decimal, localcontext
from functools import lru_cache
from threading import Lock
from types import MappingProxyType

from autosali.settings import Rejected
from autosali.updates.payload import fields, require
from autosali.updates.targets import META, instrument

from .contracts import symbols

MINUTE = 60_000
PAGE = 300
_MAX_MS = 10**13
_UNSIGNED = re.compile(r"[0-9]{1,32}(?:\.[0-9]{1,32})?")
# 两个 64 位十进制数的乘积必须精确，不能受调用方 Decimal 精度影响。
_EXACT = Context(prec=128)


@dataclass(frozen=True, slots=True)
class PublicMinute:
    symbol: str
    open_ms: int
    received_ms: int
    ready_ms: int
    uncertainty_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    contracts: Decimal
    base_volume: Decimal
    quote_volume: Decimal

    @property
    def close_ms(self) -> int:
        return self.open_ms + MINUTE

    @property
    def available_ms(self) -> int:
        return self.ready_ms + self.uncertainty_ms

    @property
    def confirmed(self) -> bool:
        return True

    def _same_trade(self, other) -> bool:
        return (
            self.open == other.open
            and self.high == other.high
            and self.low == other.low
            and self.close == other.close
            and self.contracts == other.contracts
            and self.base_volume == other.base_volume
            and self.quote_volume == other.quote_volume
        )


def _stamp(value):
    require(
        type(value) is str and re.fullmatch(r"[1-9][0-9]{12}", value),
        "公开分钟线时间戳格式不符",
    )
    return int(value)


@lru_cache(maxsize=16_384)
def _amount(value):
    # 只复用不可变十进制值，不跨页复用任何行情或时间证据。
    require(_UNSIGNED.fullmatch(value), "公开分钟线十进制数值格式不符")
    return Decimal(value)


def _grid(symbol, spec):
    if spec is None:
        return None
    if type(spec) is MappingProxyType:
        spec = dict(spec)
    fields(spec, *META, "listTime")
    require(all(type(v) is str for v in spec.values()), "公开合约规格字段类型不符")
    instrument({k: spec[k] for k in META}, symbol)
    face, lot, tick, minimum = (_amount(spec[k]) for k in ("ctVal", "lotSz", "tickSz", "minSz"))
    with localcontext(_EXACT):
        require(minimum % lot == 0, "公开合约最小张数不符合步长")
    return _stamp(spec["listTime"]), face, lot, tick


def _page(symbol, rows, received, ready, uncertainty, grid):
    if ready is None:
        ready = received
    require(
        type(received) is type(ready) is type(uncertainty) is int
        and 0 <= uncertainty <= 1001
        and 10**12 <= received - uncertainty <= received <= ready
        and ready + uncertainty < _MAX_MS,
        "公开分钟线接收时间、就绪时间或时钟误差无效",
    )
    require(isinstance(rows, (list, tuple)) and 1 <= len(rows) <= PAGE, "公开分钟线页为空或超限")
    result = []
    step = None
    with localcontext(_EXACT):
        for row in rows:
            require(
                type(row) in (list, tuple)
                and len(row) == 9
                and all(type(x) is str for x in row)
                and row[8] == "1",
                "公开分钟线列数、类型或收盘确认不符",
            )
            start = _stamp(row[0])
            require(
                start % MINUTE == 0 and start + MINUTE <= received - uncertainty,
                "公开分钟线未对齐或收盘时间不可确认",
            )
            if result:
                delta = start - result[-1].open_ms
                if step is None:
                    step = delta
                require(abs(delta) == MINUTE and delta == step, "页内分钟线重复、缺失或乱序")
            o, h, low, c, contracts, base, quote = map(_amount, row[1:8])
            require(0 < low <= o <= h and low <= c <= h, "公开分钟线高低开收价异常")
            # 每笔成交价均在该分钟低高价之间。不能用收盘价代算交易所的计价额。
            require(
                (contracts == base == quote == 0 and o == h == low == c)
                or (contracts > 0 and base > 0 and low * base <= quote <= h * base),
                "公开分钟线张数、标的币量或 USDT 成交额不符",
            )
            if grid is not None:
                listed, face, lot, tick = grid
                require(
                    start >= listed
                    and contracts * face == base
                    and contracts % lot == 0
                    and all(price % tick == 0 for price in (o, h, low, c)),
                    "公开分钟线早于上市、面值或量价格点不符",
                )
            result.append(
                PublicMinute(
                    symbol,
                    start,
                    received,
                    ready,
                    uncertainty,
                    o,
                    h,
                    low,
                    c,
                    contracts,
                    base,
                    quote,
                )
            )
    if step == -MINUTE:
        result.reverse()
    return tuple(result)


def normalize_page(
    symbol, rows, *, received_ms, ready_ms=None, uncertainty_ms=0, spec=None
) -> tuple[PublicMinute, ...]:
    """整页检查后按开盘升序返回。仅在接收即就绪时可省略 ready_ms。"""
    symbols((symbol,))
    return _page(symbol, rows, received_ms, ready_ms, uncertainty_ms, _grid(symbol, spec))


class MinuteCache:
    """按合约独立的有界分钟环。目标窗口只选精确时段，不前移、不填洞。"""

    def __init__(self, symbol, *, capacity=2880, spec=None):
        symbols((symbol,))
        require(type(capacity) is int and 1 <= capacity <= 31 * 1440, "分钟缓存容量无效")
        self._symbol = symbol
        if type(spec) in (dict, MappingProxyType):
            spec = dict(spec)
        self._grid = _grid(symbol, spec)
        self._spec = None if spec is None else MappingProxyType(spec)
        self._slots = [None] * capacity
        self._latest = 0
        self._conflicts = {}
        self._lock = Lock()

    @property
    def symbol(self):
        return self._symbol

    @property
    def spec(self):
        return self._spec

    def matches_spec(self, spec) -> bool:
        return self._spec == spec

    def ingest(self, symbol, rows, *, received_ms, ready_ms=None, uncertainty_ms=0) -> int:
        """一页一次提交，同值重叠保留首次接收证据。返回实际新增的分钟数。"""
        return self.ingest_pages(
            symbol,
            (rows,),
            received_ms=received_ms,
            ready_ms=ready_ms,
            uncertainty_ms=uncertainty_ms,
        )

    def ingest_pages(self, symbol, pages, *, received_ms, ready_ms=None, uncertainty_ms=0) -> int:
        """共用同一接收时刻的多页原子提交。独立回包应分别按原始时刻 ingest。"""
        require(type(symbol) is str and symbol == self._symbol, "公开分钟缓存合约不符")
        capacity = len(self._slots)
        batch = {}
        try:
            iterator = iter(pages)
        except TypeError:
            raise Rejected("公开分钟线批次类型不符") from None
        for index, page in enumerate(iterator):
            require(index < capacity + PAGE, "公开分钟线批次页数超限")
            bars = _page(symbol, page, received_ms, ready_ms, uncertainty_ms, self._grid)
            for bar in bars:
                prior = batch.setdefault(bar.open_ms, bar)
                require(prior is bar or prior._same_trade(bar), "同批公开分钟线重叠冲突")
            require(len(batch) <= capacity + PAGE, "公开分钟线批次超出缓存容量")
        require(batch, "公开分钟线批次为空")
        with self._lock:
            latest = max(self._latest, max(batch))
            first = latest - (capacity - 1) * MINUTE
            additions = []
            conflicts = {}
            for t, bar in batch.items():
                index = t // MINUTE % capacity
                prior = self._slots[index]
                if prior is not None and prior.open_ms == t:
                    if not prior._same_trade(bar):
                        conflicts[t] = max(bar.available_ms, prior.available_ms)
                elif t >= first:
                    additions.append((index, bar))
            if conflicts:
                # 更正不覆写已确认的历史。只隔离已看到冲突的窗口，要求独立重建或滑出。
                for t, at in conflicts.items():
                    self._conflicts[t] = min(at, self._conflicts.get(t, at))
                raise Rejected("公开分钟线出现更正，请重新核实该合约")
            require(max(batch) >= first, "本页已超出分钟缓存保留区间")
            for index, bar in additions:
                self._slots[index] = bar
            self._latest = latest
            if self._conflicts:
                self._conflicts = {t: at for t, at in self._conflicts.items() if t >= first}
            return len(additions)

    def window(self, target_ms, *, cutoff_ms, length=1440) -> tuple[PublicMinute, ...]:
        """按宿主协商的可见时点截取，末根开于 T−2 分，收于 T−1 分。"""
        capacity = len(self._slots)
        require(type(length) is int and 1 <= length <= capacity, "请求的分钟窗口长度无效")
        require(
            type(target_ms) is type(cutoff_ms) is int
            and 10**12 + (length + 1) * MINUTE <= target_ms < _MAX_MS
            and target_ms % MINUTE == 0
            and target_ms - MINUTE <= cutoff_ms < target_ms,
            "公开分钟线目标或冻结时刻不符",
        )
        end = target_ms - MINUTE
        start = end - length * MINUTE
        with self._lock:
            require(start > self._latest - capacity * MINUTE, "请求的分钟窗口已淘汰")
            index = start // MINUTE % capacity
            result = self._slots[index : index + length]
            if len(result) < length:
                result.extend(self._slots[: length - len(result)])
            if self._conflicts and any(
                start <= t < end and at <= cutoff_ms for t, at in self._conflicts.items()
            ):
                raise Rejected("公开分钟线窗口包含未核实的更正")
        # 引用已按环中顺序冻结。仅校验本窗口的时间证据，不重算原始价量和网格。
        for bar, t in zip(result, range(start, end, MINUTE), strict=True):
            if bar is None or bar.open_ms != t:
                raise Rejected("公开分钟线窗口缺失")
            if bar.ready_ms + bar.uncertainty_ms > cutoff_ms:
                raise Rejected("公开分钟线在冻结时尚不可用")
        return tuple(result)
