"""匿名模拟目录和公开行情目录的时点交集。绝不从有数据的子集反推名单。"""

import re
from dataclasses import dataclass
from decimal import Decimal

from .abi.contracts import symbols
from .abi.market_input import CLOSE_LAG, FREEZE, GRID, MINUTE, MarketInput, encode
from .okx.notices import banned_at
from .okx.products import parse_instrument
from .okx.reviews import quarantined
from .okx.wire import SYMBOL
from .settings import Rejected
from .updates.payload import require, sha
from .updates.targets import META, instrument

SPEC = (*META, "listTime")


@dataclass(frozen=True, slots=True)
class Listing:
    symbol: str
    demo: tuple[str, ...]
    market: tuple[str, ...]

    @property
    def spec(self):
        return dict(zip(SPEC, self.market, strict=True))


@dataclass(frozen=True, slots=True)
class Universe:
    plan: MarketInput
    target_ms: int
    members: tuple[Listing, ...]
    excluded: tuple[tuple[str, str], ...]
    # 两份原始目录分别绑定摘要、收包时刻、最晚可用时刻及校时误差。
    demo: tuple[str, int, int, int]
    market: tuple[str, int, int, int]

    @property
    def cutoff_ms(self):
        return self.target_ms - FREEZE

    @property
    def last_close_ms(self):
        return self.target_ms - CLOSE_LAG

    @property
    def first_open_ms(self):
        return self.last_close_ms - self.plan.minutes * MINUTE

    @property
    def names(self):
        return tuple(m.symbol for m in self.members)

    def proof(self):
        return {
            "target_ms": self.target_ms,
            "cutoff_ms": self.cutoff_ms,
            "first_open_ms": self.first_open_ms,
            "last_close_ms": self.last_close_ms,
            "spec_fields": SPEC,
            "members": [(m.symbol, m.demo, m.market) for m in self.members],
            "excluded": self.excluded,
            "catalog_fields": ["sha256", "received_ms", "ready_ms", "uncertainty_ms"],
            "demo": self.demo,
            "market": self.market,
        }

    @property
    def digest(self):
        return sha(encode(self.proof()))


def _catalog(doc, source, target):
    require(
        type(doc) is dict
        and doc.get("source") == source
        and doc.get("code") == "0"
        and type(doc.get("data")) is list
        and 0 < len(doc["data"]) <= 8192,
        "公开清单来源、响应或长度异常",
    )
    recv, ready, margin = (doc.get(k) for k in ("received_ms", "ready_ms", "uncertainty_ms"))
    require(
        all(type(t) is int for t in (recv, ready, margin))
        and 0 <= margin <= 1001
        and recv <= ready
        and target - GRID.step <= recv - margin
        and ready + margin <= target - FREEZE,
        "清单已陈旧、时钟异常或到达过晚",
    )
    entries = {}
    for row in doc["data"]:
        require(
            type(row) is dict and type(row.get("instId")) is str and row["instId"],
            "清单缺少合约身份",
        )
        name = row["instId"]
        require(name not in entries, "清单合约重复")
        entries[name] = row
    # 只绑定输入字段。接口附带的 msg 等传输说明不改变名册，原始字节由上游独立核对。
    content = {
        k: doc[k] for k in ("code", "source", "data", "received_ms", "ready_ms", "uncertainty_ms")
    }
    return entries, (sha(encode(content)), recv, ready, margin)


def _spec(row, first):
    name = row["instId"]
    require(
        type(row.get("listTime")) is str and re.fullmatch("[1-9][0-9]{12}", row["listTime"]),
        "上市时刻无效",
    )
    parse_instrument(row, first)
    require(row.get("instFamily") == row.get("uly") == name[:-5], "合约族或标的错配")
    instrument({k: row.get(k) for k in META}, name)
    return tuple(row[k] for k in SPEC)


def freeze_universe(plan, target_ms, *, demo, market):
    """两个来源分别核验时间，在任何分币预热、资金费筛选或席位决策之前确定全集。"""
    require(type(plan) is MarketInput and GRID.accepts(target_ms), "目标日历或输入协议不符")
    left, d = _catalog(demo, "okx-demo-public", target_ms)
    right, p = _catalog(market, "okx-public", target_ms)
    first = target_ms - CLOSE_LAG - MINUTE * plan.minutes
    blocked = banned_at(target_ms - FREEZE) | quarantined(target_ms - FREEZE)
    members, excluded = [], []
    for name in sorted(left.keys() | right.keys()):
        if not SYMBOL.fullmatch(name):
            continue
        if name not in left or name not in right:
            excluded.append((name, "demo_missing" if name not in left else "market_missing"))
            continue
        if name in blocked:
            excluded.append((name, "quarantined"))
            continue
        try:
            a, b = left[name], right[name]
            start = max(int(a["listTime"]), int(b["listTime"]))
            if start > first:
                excluded.append((name, "listed_after_window_start"))
                continue
            pair = Listing(name, _spec(a, first), _spec(b, first))
            require(Decimal(a["ctVal"]) == Decimal(b["ctVal"]), "面值冲突")
        except (Rejected, KeyError, TypeError, ValueError, ArithmeticError):
            excluded.append((name, "invalid_spec"))
            continue
        members.append(pair)
    symbols(tuple(m.symbol for m in members))
    return Universe(plan, target_ms, tuple(members), tuple(excluded), d, p)
