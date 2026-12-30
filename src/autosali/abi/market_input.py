"""只读行情输入候选。权重签名、策略、账户与委托均在本协议之外。"""

import json
import re
from dataclasses import dataclass

from autosali.settings import Rejected
from autosali.updates.payload import fields, require, sha

from .contracts import OPEN, Grid

REQUEST = "autosali.market-input.v1"
BATCH = "autosali.market-batch.v1"
GRID = Grid(900, 84_600_000)
MINUTE = 60_000
CLOSE_LAG = MINUTE
FREEZE = 10_000
ISSUE = 5_000
MAX_BARS = 2880
# 仅列出宿主能交付的数据。报价额是 volCcyQuote，不能从收盘价和张数估算。
COLUMNS = (
    "open_ms",
    "close_ms",
    "open",
    "high",
    "low",
    "close",
    "contracts",
    "base_volume",
    "quote_volume",
    "confirmed",
    "received_ms",
    "ready_ms",
    "uncertainty_ms",
)


def encode(value):
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    except (TypeError, ValueError, RecursionError):
        raise Rejected("行情输入须为有限的纯数据") from None


@dataclass(frozen=True, slots=True)
class MarketInput:
    model_sha256: str
    minutes: int
    funding: tuple[tuple[str, int], ...]

    def __post_init__(self):
        require(
            type(self.model_sha256) is str
            and re.fullmatch("[a-f0-9]{64}", self.model_sha256)
            and type(self.minutes) is int
            and 1 <= self.minutes <= MAX_BARS,
            "模型摘要或分钟窗口不支持",
        )
        require(
            type(self.funding) is tuple
            and len(self.funding) <= 2
            and all(type(x) is tuple and len(x) == 2 for x in self.funding)
            and tuple(s for s, _ in self.funding)
            in ((), ("current",), ("history",), ("current", "history"))
            and all(
                type(age) is int and 0 < age <= (900_000 if s == "current" else 86_400_000)
                for s, age in self.funding
            ),
            "资金费来源、顺序或时效不支持",
        )

    def declaration(self):
        return {
            "schema": REQUEST,
            "universe": OPEN,
            "coverage": "complete",
            "horizon_seconds": GRID.seconds,
            "minutes": self.minutes,
            "columns": list(COLUMNS),
            "quote_currency": "USDT",
            "last_close_offset_ms": -CLOSE_LAG,
            "freeze_offset_ms": -FREEZE,
            "issue_offset_ms": -ISSUE,
            "funding": [{"source": source, "max_age_ms": age} for source, age in self.funding],
        }

    @property
    def digest(self):
        return sha(encode(self.declaration()))


def negotiate(index, manifest, *, model_sha256):
    """传入已核验来源的两份声明。返回 None 仅表示二者均未申请扩展，不授予任何权限。"""
    require(type(index) is type(manifest) is dict, "模型索引或清单格式异常")
    key = "market_input"
    if key not in index and key not in manifest:
        return None
    a, b = index.get(key), manifest.get(key)
    require(type(a) is type(b) is dict and encode(a) == encode(b), "两处行情输入声明不一致")
    rates = a.get("funding")
    require(type(rates) is list and len(rates) <= 2, "资金费来源未声明")
    for rate in rates:
        fields(rate, "source", "max_age_ms")
    plan = MarketInput(
        model_sha256, a.get("minutes"), tuple((r["source"], r["max_age_ms"]) for r in rates)
    )
    # 逐字节比较，禁止 True == 1、浮点冒充整数或夹带可执行字段。
    require(encode(a) == encode(plan.declaration()), "宿主不支持所请求的行情输入版本、字段或时序")
    return plan
