"""OKX 公开资金费逐条解码。只读已核验成功响应的 data 行，费率为原始比率。

https://www.okx.com/docs-v5/en/#public-data-rest-api-get-funding-rate
https://www.okx.com/docs-v5/en/#public-data-rest-api-get-funding-rate-history

received_ms 必须由采集端在收齐响应时独立记录，并已投影到交易所 UTC 毫秒。
交易所 ts 是数据返回时间，fundingTime 是结算时间，两者都不能代替收包时间。
交易所事件须不晚于最早可能收包时刻，消费方只能从最晚可能收包时刻起使用。
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, fields
from decimal import Decimal
from typing import Literal

from autosali.updates.payload import require

from .contracts import symbols

Source = Literal["current", "history"]


def _ms(value):
    return type(value) is int and 10**12 <= value < 10**13


def _duration(value):
    return type(value) is int and value >= 0


def _time(row, key, *, optional=False):
    value = row.get(key)
    if optional and (key not in row or value == ""):
        return None
    require(
        type(value) is str and re.fullmatch(r"[1-9][0-9]{12}", value),
        f"资金费 {key} 须为 UTC 毫秒时间戳",
    )
    return int(value)


def _number(row, key, *, optional=False):
    value = row.get(key)
    if optional and (key not in row or value == ""):
        return None
    require(
        type(value) is str and re.fullmatch(r"-?[0-9]{1,32}(?:\.[0-9]{1,32})?", value),
        f"资金费 {key} 缺失或数值格式异常",
    )
    return Decimal(value)


@dataclass(frozen=True, slots=True, kw_only=True)
class Funding:
    """保留来源和两种不同时间。两接口的 funding_rate 都是预估值。"""

    source: Source
    symbol: str
    received_ms: int
    uncertainty_ms: int
    funding_ms: int
    funding_rate: Decimal
    method: str
    formula_type: str
    realized_rate: Decimal | None = None
    exchange_ms: int | None = None
    next_funding_ms: int | None = None
    previous_funding_ms: int | None = None
    settlement_state: str | None = None
    settlement_rate: Decimal | None = None
    min_funding_rate: Decimal | None = None
    max_funding_rate: Decimal | None = None
    interest_rate: Decimal | None = None
    impact_value: Decimal | None = None
    premium: Decimal | None = None

    def __post_init__(self):
        symbols((self.symbol,))
        require(
            _ms(self.received_ms)
            and _duration(self.uncertainty_ms)
            and self.uncertainty_ms <= 1001
            and _ms(self.received_ms - self.uncertainty_ms)
            and _ms(self.available_ms),
            "缺少有效的资金费收包时间或时钟误差",
        )
        require(
            _ms(self.funding_ms) and self.formula_type in ("noRate", "withRate"),
            "资金费结算时刻或公式类型异常",
        )
        extras = (
            self.settlement_rate,
            self.min_funding_rate,
            self.max_funding_rate,
            self.interest_rate,
            self.impact_value,
            self.premium,
        )
        require(
            all(
                type(v) is Decimal and v.is_finite()
                for v in (self.funding_rate, self.realized_rate, *extras)
                if v is not None
            )
            and self.funding_rate is not None,
            "资金费数值无效",
        )
        earliest = self.received_ms - self.uncertainty_ms
        if self.source == "history":
            require(
                self.method in ("current_period", "next_period")
                and self.realized_rate is not None
                and self.previous_funding_ms is None
                and self.exchange_ms is self.next_funding_ms is self.settlement_state is None
                and all(v is None for v in extras),
                "历史资金费未提供结算值、机制无效或混入当前字段",
            )
            require(self.funding_ms <= earliest, "历史资金费结算时间晚于最早可能收包时间")
            return
        require(
            self.source == "current"
            and self.method == "current_period"
            and self.realized_rate is None
            and self.settlement_state in ("processing", "settled")
            and _ms(self.exchange_ms)
            and _ms(self.next_funding_ms),
            "当前资金费机制或结算字段无效",
        )
        require(self.exchange_ms <= earliest, "当前资金费 ts 晚于最早可能收包时间")
        require(self.available_ms < self.funding_ms, "最晚可能收包时间已到当前结算时点")
        require(self.funding_ms < self.next_funding_ms, "下一结算时间未晚于本次结算时间")
        require(
            self.previous_funding_ms is None
            or _ms(self.previous_funding_ms)
            and self.previous_funding_ms <= self.exchange_ms,
            "上次结算时间无效或晚于当前资金费 ts",
        )
        low, high = self.min_funding_rate, self.max_funding_rate
        require(
            (
                low is high is None
                or low is not None
                and high is not None
                and low <= self.funding_rate <= high
            )
            and (self.impact_value is None or self.impact_value >= 0),
            "当前资金费上下限或深度加权金额异常",
        )

    @property
    def available_ms(self) -> int:
        """保守可见时刻，禁止按下载后的内容改写先前输入。"""
        return self.received_ms + self.uncertainty_ms

    @property
    def event_ms(self) -> int:
        return self.exchange_ms if self.exchange_ms is not None else self.funding_ms


_EVENT_FIELDS = tuple(
    f.name for f in fields(Funding) if f.name not in ("received_ms", "uncertainty_ms")
)


def _base(row, symbol):
    require(type(row) is dict and row.get("instType") == "SWAP", "资金费记录须为永续合约")
    require(row.get("instId") == symbol, "资金费合约错配")
    return {
        "symbol": symbol,
        "funding_ms": _time(row, "fundingTime"),
        "funding_rate": _number(row, "fundingRate"),
        "formula_type": row.get("formulaType"),
        "method": row.get("method"),
    }


def current_funding(row, symbol, *, received_ms: int, uncertainty_ms: int = 0) -> Funding:
    """funding-rate。settFundingRate 在处理中指当次，完成后指上次，不能外推结算时刻。"""
    base = _base(row, symbol)
    require(
        "realizedRate" not in row and row.get("nextFundingRate", "") == "", "当前资金费语义冲突"
    )
    return Funding(
        **base,
        source="current",
        received_ms=received_ms,
        uncertainty_ms=uncertainty_ms,
        exchange_ms=_time(row, "ts"),
        next_funding_ms=_time(row, "nextFundingTime"),
        # 部分公开响应另带 prevFundingTime，缺失时不按下一间隔倒推。
        previous_funding_ms=_time(row, "prevFundingTime", optional=True),
        settlement_state=row.get("settState"),
        settlement_rate=_number(row, "settFundingRate", optional=True),
        min_funding_rate=_number(row, "minFundingRate", optional=True),
        max_funding_rate=_number(row, "maxFundingRate", optional=True),
        interest_rate=_number(row, "interestRate", optional=True),
        impact_value=_number(row, "impactValue", optional=True),
        premium=_number(row, "premium", optional=True),
    )


def history_funding(row, symbol, *, received_ms: int, uncertainty_ms: int = 0) -> Funding:
    """funding-rate-history。历史行无返回时戳，只能从独立收包记录起看到 realizedRate。"""
    base = _base(row, symbol)
    require(
        not {
            "ts",
            "nextFundingTime",
            "prevFundingTime",
            "nextFundingRate",
            "settState",
            "settFundingRate",
        }.intersection(row),
        "历史资金费混入当前字段",
    )
    return Funding(
        **base,
        source="history",
        received_ms=received_ms,
        uncertainty_ms=uncertainty_ms,
        realized_rate=_number(row, "realizedRate"),
    )


def funding_at(
    rows: Iterable[Funding],
    symbol: str,
    *,
    source: Source,
    cutoff_ms: int,
    max_age_ms: int,
    uncertainty_ms: int = 0,
) -> Funding:
    """选取最早可能截止时已收到、最晚可能截止时仍有效的同币同源最新记录。

    max_age_ms 含边界。当前从交易所 ts 起算，且到 fundingTime 即失效。
    历史从已结算的 fundingTime 起算，重新拉取不会刷新时效。这里的
    uncertainty_ms 是截止时钟误差，收包时钟误差已单独保存在每条记录中。
    """
    symbols((symbol,))
    require(
        source in ("current", "history")
        and _ms(cutoff_ms)
        and _duration(max_age_ms)
        and _duration(uncertainty_ms)
        and _ms(cutoff_ms - uncertainty_ms)
        and _ms(cutoff_ms + uncertainty_ms)
        and isinstance(rows, Iterable),
        "资金费筛选条件异常",
    )
    earliest, latest = cutoff_ms - uncertainty_ms, cutoff_ms + uncertainty_ms
    best = None
    conflict = False
    for item in rows:
        require(type(item) is Funding, "资金费输入未经规范化")
        if item.symbol != symbol or item.source != source or item.available_ms > earliest:
            continue
        if best is None or item.event_ms > best.event_ms:
            best, conflict = item, False
        elif item.event_ms == best.event_ms:
            # 同一交易所事件多次下载，只保留首次可证明的观察。冲突不能按包序覆盖。
            if (item.available_ms, item.received_ms) < (best.available_ms, best.received_ms):
                best, item = item, best
            if any(getattr(item, k) != getattr(best, k) for k in _EVENT_FIELDS):
                conflict = True
    require(best is not None, "截止时未收到该合约所需的资金费记录")
    require(not conflict, "同一时点资金费记录冲突")
    require(latest - best.event_ms <= max_age_ms, "资金费记录已陈旧")
    require(source == "history" or latest < best.funding_ms, "当前资金费预估已到结算时点")
    return best
