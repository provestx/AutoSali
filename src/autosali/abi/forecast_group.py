"""独立复评网格的离线输出验收。只处理本机规范化的数值，不注册组件或授予下单权限。

每个期限携带原目标、标的和输入摘要。期限描述预测所覆盖的区间，下一次复评
一律需要新的一整组。这里的字段是离线测试投影，不更改原有 Prediction 协议。
"""

import re
from dataclasses import InitVar, dataclass, field
from decimal import Decimal

from autosali.updates.payload import fields, require

from .contracts import DAY, Grid, symbols, validity
from .market_input import FREEZE, ISSUE, MINUTE

REVIEW = Grid(900, DAY - 900_000)
HORIZONS = (900, 1800, 3600, 7200)
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def _pin(value):
    require(type(value) is str and re.fullmatch(r"[a-f0-9]{64}", value), "缺少可信来源摘要")


def _quantity(value, *, raw=False):
    require(
        type(value) is str and re.fullmatch(r"-?[0-9]{1,16}(?:\.[0-9]{1,48})?", value),
        "预测值须为有界十进制字符串",
    )
    result = Decimal(value)
    require(raw or -10000 <= result <= 10000, "预测基点超出范围")
    return result


def _time(value):
    return type(value) is int and 10**12 <= value < 10**13


def _margin(value):
    return type(value) is int and 0 <= value <= 1001


@dataclass(frozen=True, slots=True, kw_only=True)
class ForecastSpec:
    """宿主提供的独立约束。首个目标不等于最早签发时刻，后者包含实际核验限制。"""

    model_version: str
    model_sha256: str
    weight_revision: str
    weight_sha256: str
    first_target_ms: int
    until_ms: int
    not_before_ms: int
    probability_source: str
    mean_source: str
    quantile_sources: tuple[str, str, str]
    # 原件用途由宿主核实。该值不扩大离线预检回执的消费权限。
    source_scope: str = "offline"

    def __post_init__(self):
        require(self.source_scope in ("offline", "okx-demo"), "发行用途无效")
        _pin(self.model_sha256)
        _pin(self.weight_sha256)
        validity(self.first_target_ms, self.until_ms)
        require(
            REVIEW.accepts(self.first_target_ms)
            and _time(self.first_target_ms)
            and _time(self.until_ms)
            and _time(self.not_before_ms)
            and self.not_before_ms < self.until_ms,
            "模型与权重有效期或核验时刻无效",
        )
        sources = self.quantile_sources
        require(
            type(sources) is tuple
            and len(sources) == 3
            and all(
                type(v) is str and _LABEL.fullmatch(v)
                for v in (
                    self.model_version,
                    self.weight_revision,
                    self.probability_source,
                    self.mean_source,
                    *sources,
                )
            )
            and not sources[1].endswith(".projected"),
            "版本、修订或预测来源缺失",
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class ForecastReceipt:
    """单币在本次全池输入的主机记录。合成回执只用于复算，不声称真实签发。"""

    symbol: str
    input_sha256: str
    target_ms: int
    cutoff_ms: int
    input_received_ms: int
    ready_ms: int
    issued_ms: int
    received_ms: int
    uncertainty_ms: int
    synthetic: bool

    def __post_init__(self):
        symbols((self.symbol,))
        _pin(self.input_sha256)
        t, u = self.target_ms, self.uncertainty_ms
        require(
            type(self.synthetic) is bool
            and _margin(u)
            and REVIEW.accepts(t)
            and all(
                _time(ms)
                for ms in (
                    t,
                    self.cutoff_ms,
                    self.input_received_ms,
                    self.ready_ms,
                    self.issued_ms,
                    self.received_ms,
                )
            )
            and t - MINUTE == self.cutoff_ms <= self.input_received_ms - u
            and self.input_received_ms <= self.ready_ms
            and self.ready_ms + u <= t - FREEZE
            and t - ISSUE <= self.issued_ms - u
            and self.issued_ms <= self.received_ms
            and self.received_ms + u < t,
            "目标格、末根收盘、输入收齐、就绪、签发或回执时间不符",
        )


@dataclass(frozen=True, slots=True)
class ForecastHead:
    symbol: str
    input_sha256: str
    horizon_seconds: int
    target_ms: int
    end_ms: int
    probability: Decimal
    up: bool
    decision_score: int
    mean_bps: Decimal
    q05_bps: Decimal
    q50_bps: Decimal
    q95_bps: Decimal
    projected: bool
    raw_q50_bps: Decimal | None
    probability_source: str
    direction_source: str
    mean_source: str
    quantile_sources: tuple[str, str, str]


@dataclass(frozen=True, slots=True)
class ForecastGroup:
    spec: ForecastSpec
    receipt: ForecastReceipt
    payload: InitVar[dict]
    _heads: tuple[ForecastHead, ...] = field(init=False, repr=False)

    def __post_init__(self, payload):
        heads = _validated_heads(self.spec, self.receipt, payload)
        object.__setattr__(self, "_heads", heads)

    @property
    def trading_authority(self):
        return False

    @property
    def next_review_ms(self):
        return self.receipt.target_ms + REVIEW.step

    @property
    def expires_ms(self):
        return min(self.next_review_ms, self.spec.until_ms)

    def require_current(self, *, target_ms, now_ms, uncertainty_ms=0) -> tuple[ForecastHead, ...]:
        """只读本格已收齐的整组输出。长头的终点不能延长当前窗口的使用期限。"""
        r = self.receipt
        require(
            _time(target_ms)
            and target_ms == r.target_ms
            and _time(now_ms)
            and _margin(uncertainty_ms)
            and r.received_ms + r.uncertainty_ms <= now_ms - uncertainty_ms
            and now_ms + uncertainty_ms < self.expires_ms,
            "预测尚未收齐、已跨复评格或超过有效期",
        )
        return self._heads


def _head(spec, receipt, row):
    fields(
        row,
        "symbol",
        "input_sha256",
        "target_ms",
        "horizon_seconds",
        "end_ms",
        "pUp",
        "direction",
        "decisionScore",
        "returnBps",
        "q05Bps",
        "q50Bps",
        "q95Bps",
        "projected",
        "rawQ50Bps",
        "sources",
    )
    h, target = row["horizon_seconds"], receipt.target_ms
    require(
        type(h) is int
        and h in HORIZONS
        and row["symbol"] == receipt.symbol
        and row["input_sha256"] == receipt.input_sha256
        and _time(row["target_ms"])
        and row["target_ms"] == target
        and _time(row["end_ms"])
        and row["end_ms"] == target + h * 1000,
        "预测期限、目标格、合约或输入摘要错配",
    )
    probability, mean, low, mid, high = (
        _quantity(row[k]) for k in ("pUp", "returnBps", "q05Bps", "q50Bps", "q95Bps")
    )
    up, score, projected = row["direction"], row["decisionScore"], row["projected"]
    require(
        0 < probability < 1 and up is (mean > 0) and type(score) is int and score == int(up),
        "独立概率、均值方向或二值类别不符",
    )
    require(type(projected) is bool and low <= mid <= high, "分位未按序或缺少投影标记")
    raw = row["rawQ50Bps"]
    if raw is None:
        require(not projected, "投影分位缺少投影前中位数")
    else:
        raw = _quantity(raw, raw=True)
        require(
            mid == max(low, min(raw, high)) and projected == (mid != raw),
            "原始中位数、边界投影或投影标记不符",
        )
    q05, q50, q95 = spec.quantile_sources
    if projected:
        q50 += ".projected"
    require(
        row["sources"]
        == {
            "pUp": spec.probability_source,
            "direction": "mean.sign",
            "returnBps": spec.mean_source,
            "q05Bps": q05,
            "q50Bps": q50,
            "q95Bps": q95,
        },
        "概率、方向、均值或分位来源不符",
    )
    return ForecastHead(
        receipt.symbol,
        receipt.input_sha256,
        h,
        target,
        row["end_ms"],
        probability,
        up,
        score,
        mean,
        low,
        mid,
        high,
        projected,
        raw,
        spec.probability_source,
        "mean.sign",
        spec.mean_source,
        (q05, q50, q95),
    )


def _validated_heads(spec, receipt, payload):
    require(type(spec) is ForecastSpec and type(receipt) is ForecastReceipt, "缺少宿主约束或回执")
    fields(
        payload,
        "scope",
        "trading_authority",
        "model_version",
        "model_sha256",
        "weight_revision",
        "weight_sha256",
        "cutoff_ms",
        "issued_ms",
        "step_seconds",
        "next_review_ms",
        "expires_ms",
        "units",
        "heads",
    )
    t = receipt.target_ms
    require(
        payload["scope"] == "offline"
        and payload["trading_authority"] is False
        and all(
            payload[k] == getattr(spec, k)
            for k in ("model_version", "model_sha256", "weight_revision", "weight_sha256")
        ),
        "模型或权重身份不符，或请求超出离线用途",
    )
    require(
        all(
            type(payload[k]) is int
            for k in ("step_seconds", "cutoff_ms", "issued_ms", "next_review_ms", "expires_ms")
        )
        and spec.first_target_ms <= t < spec.until_ms
        and spec.not_before_ms <= receipt.issued_ms - receipt.uncertainty_ms
        # 首格数值可在合成时钟下重放，实际签发不可早于有效期交集。
        and (
            receipt.synthetic or spec.first_target_ms <= receipt.issued_ms - receipt.uncertainty_ms
        )
        and payload["cutoff_ms"] == receipt.cutoff_ms
        and payload["issued_ms"] == receipt.issued_ms
        and payload["step_seconds"] == REVIEW.seconds
        and payload["next_review_ms"] == t + REVIEW.step
        and payload["expires_ms"] == min(t + REVIEW.step, spec.until_ms),
        "预测有效区间、复评步长、特征截止或签发时钟错误",
    )
    require(
        payload["units"]
        == {
            "time": "unix_ms_utc",
            "horizon": "seconds",
            "pUp": "ratio",
            "return": "bps",
            "quantiles": "bps",
            "decisionScore": "class-only.v1",
        },
        "预测量纲或方向分语义不兼容",
    )
    rows = payload["heads"]
    require(type(rows) is list and len(rows) == len(HORIZONS), "期限组不完整")
    heads = tuple(
        sorted((_head(spec, receipt, row) for row in rows), key=lambda h: h.horizon_seconds)
    )
    require(tuple(h.horizon_seconds for h in heads) == HORIZONS, "期限组重复或缺失")
    return heads


def validate_group(spec: ForecastSpec, receipt: ForecastReceipt, payload: dict) -> ForecastGroup:
    """宿主独立传入已核对的组件身份与时钟，不从候选输出取授权或回执。"""
    return ForecastGroup(spec, receipt, payload)
