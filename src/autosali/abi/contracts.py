"""模型、策略与宿主之间唯一共享的数据类型。全部时刻为 UTC 毫秒。"""

import re
from dataclasses import dataclass
from decimal import Decimal

from autosali.updates.payload import require

ABI = "1.2.0"
PREDICTION = "provmo.forecast.v1"
INTENT = "autosali.intent.v1"
OUTPUTS = ("pUp", "direction", "returnBps", "q05Bps", "q50Bps", "q95Bps")
RISK = "isolated-net-no-add-reduce-only.v1"
DAY = 86_400_000
NATIVE = "native"
TRANSFER = "extrapolated"
OPEN = "okx-demo-linear-usdt-swaps"
LIST = "declared-symbols"


def symbols(items, *, required=True):
    require(
        type(items) in (list, tuple)
        and (1 if required else 0) <= len(items) <= 1024
        and all(type(x) is str and re.fullmatch("[A-Z0-9]{1,32}-USDT-SWAP", x) for x in items)
        and len(set(items)) == len(items),
        "目标币列表为空、重复、超限或并非 USDT 永续合约",
    )
    return tuple(items)


def period(seconds):
    require(
        type(seconds) is int and 60 <= seconds <= 86400 and seconds % 60 == 0,
        "周期须为 60 至 86400 秒之间的整数分钟",
    )
    return seconds


def validity(first, until):
    require(
        type(first) is type(until) is int and 0 < first < until < 253402300800000,
        "有效期必须为有序的 UTC 毫秒半开区间",
    )


@dataclass(frozen=True, slots=True)
class Grid:
    seconds: int
    last_offset_ms: int = DAY - 1

    def __post_init__(self):
        period(self.seconds)
        require(type(self.last_offset_ms) is int and 0 <= self.last_offset_ms < DAY, "日历上界无效")

    @property
    def step(self):
        return self.seconds * 1000

    def next(self, now):
        # 每日 UTC 零点重新对齐。专用部署可额外排除跨日标签。
        day, offset = divmod(now, DAY)
        candidate = (offset // self.step + 1) * self.step
        if candidate > self.last_offset_ms:
            return (day + 1) * DAY
        return day * DAY + candidate

    def accepts(self, target):
        return type(target) is int and target > 0 and self.next(target - 1) == target


@dataclass(frozen=True, slots=True)
class Capability:
    digest: str
    version: str
    grid: Grid
    native: tuple[str, ...]
    extrapolated: tuple[str, ...]
    first: int
    until: int
    scope: str
    universe: str = LIST

    def __post_init__(self):
        validity(self.first, self.until)
        symbols(self.native)
        symbols(self.native + self.extrapolated)
        require(self.universe in (OPEN, LIST), "模型未声明受支持的候选范围")
        require(self.universe != OPEN or not self.extrapolated, "动态外推和静态名单冲突")
        require(self.scope in ("offline", "okx-demo"), "预测用途不兼容")
        require(re.fullmatch("[a-f0-9]{64}", self.digest), "模型摘要无效")

    def route(self, symbol, target):
        require(self.grid.accepts(target), "目标时刻不在模型日历格上")
        require(self.first <= target < self.until, "部署尚未生效或已过期")
        symbols((symbol,))
        require(
            self.universe == OPEN or symbol in self.native + self.extrapolated,
            "签名模型未开放目标币",
        )
        return NATIVE if symbol in self.native else TRANSFER


@dataclass(frozen=True, slots=True)
class Prediction:
    """模型的方向、收益和概率是三个独立输出。序列化时十进制数用字符串。"""

    model: str
    version: str
    symbol: str
    horizon: int
    target: int
    cutoff: int
    issued: int
    expires: int
    mode: str
    quality: str
    scope: str
    probability: Decimal
    up: bool
    score: Decimal
    mean: Decimal
    q05: Decimal
    q50: Decimal
    q95: Decimal
    direction_source: str
    mean_source: str
    quantile_sources: tuple[str, ...]

    def check(self, capability, symbol, target):
        mode = capability.route(symbol, target)
        require(
            (self.model, self.version, self.symbol, self.horizon, self.target, self.mode)
            == (
                capability.digest,
                capability.version,
                symbol,
                capability.grid.seconds,
                target,
                mode,
            ),
            "模型、目标币、模式或周期与预测不符",
        )
        require(
            self.scope == capability.scope
            and self.quality == ("native-demo" if mode == NATIVE else "unvalidated-transfer"),
            "预测用途或外推质量标识不符",
        )
        require(
            all(type(t) is int for t in (self.cutoff, self.issued, self.target, self.expires))
            and 0 < self.cutoff <= target - 10_000
            and target - 5000 <= self.issued < target
            and self.expires == min(target + capability.grid.step, capability.until),
            "预测截止、签发时钟或有效期不符",
        )
        require(
            all(
                type(x) is Decimal and x.is_finite() and abs(x) <= 10000
                for x in (self.probability, self.score, self.mean, self.q05, self.q50, self.q95)
            )
            and 0 < self.probability < 1
            and 0 <= self.score <= 1
            and type(self.up) is bool
            and self.q05 <= self.q50 <= self.q95
            and 1 <= len(self.quantile_sources) <= 3
            and all(
                type(s) is str and 0 < len(s) <= 64
                for s in (self.direction_source, self.mean_source, *self.quantile_sources)
            ),
            "预测概率、方向、收益、风险区间或来源无效",
        )
        return self


@dataclass(frozen=True, slots=True)
class Portfolio:
    """只读归一化持仓。数量为目标权益基点，负数表示空头。"""

    positions: tuple[tuple[str, int], ...]
    slots: int
    cost_bps: Decimal

    def __post_init__(self):
        symbols(tuple(k for k, _ in self.positions), required=False)
        require(
            type(self.slots) is int
            and 1 <= self.slots <= 5
            and all(type(q) is int and 0 < abs(q) <= 1000000 for _, q in self.positions),
            "组合持仓或确认席位无效",
        )
        require(
            type(self.cost_bps) is Decimal
            and self.cost_bps.is_finite()
            and 0 <= self.cost_bps <= 10000,
            "缺少可核验的交易成本",
        )


@dataclass(frozen=True, slots=True)
class Intent:
    strategy_id: str
    version: str
    strategy: str
    model: str
    symbol: str
    target: int
    horizon: int
    mode: str
    action: str
    target_bps: int
    review_at: int
    stop_loss_bps: int
    take_profit_bps: int
    risk: str
    reason: str

    @property
    def side(self):
        return "long" if self.target_bps > 0 else "short" if self.target_bps < 0 else "flat"
