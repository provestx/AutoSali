"""策略包只有固定枚举、版本和整数。所有收益输入均为基点。"""

import json
import re
from dataclasses import asdict, dataclass
from decimal import Decimal
from importlib.metadata import version as installed_version
from typing import TYPE_CHECKING

from autosali.updates.payload import decode, require, sha, version

if TYPE_CHECKING:
    from .parameters import Parameters
    from .portfolio import FiveRule

APP = installed_version("autosali")
ENGINE = "autosali.direction.3m.v1"
PACK = "autosali.strategy.v1"
INDEX = "autosali.strategies.v1"
LIMIT = 32
MAX_INDEX = 32768
MAX_PACK = 1024
INVALID = "策略数据格式或范围不符"
CHANGED = "策略版本或摘要已变化，请重新检查并确认"


def encode(obj):
    return (json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def fields(obj, *keys):
    require(type(obj) is dict and obj.keys() == set(keys), INVALID)


def matches(value, pattern):
    require(type(value) is str and re.fullmatch(pattern, value), INVALID)


def number(value, low, high):
    require(type(value) is int and low <= value <= high, INVALID)


def semver(value):
    matches(value, r"[0-9]+\.[0-9]+\.[0-9]+")
    return version(value)


@dataclass(frozen=True, slots=True)
class Rule:
    schema: str
    id: str
    version: str
    engine: str
    minApp: str
    maxAppExclusive: str
    horizonSeconds: int
    longPercent: int
    shortPercent: int
    floorBps: int
    comparisonBps: int
    maxPositions: int

    @classmethod
    def parse(cls, obj):
        fields(obj, *cls.__annotations__)
        rule = cls(**obj)
        require(rule.schema == PACK and rule.engine == ENGINE, "策略格式或执行器不兼容")
        matches(rule.id, r"conservative|(?:balanced|explore)(?:-[1-9][0-9]{0,2})?")
        semver(rule.version)
        require(semver(rule.minApp) < semver(rule.maxAppExclusive), INVALID)
        number(rule.horizonSeconds, 180, 180)
        number(rule.longPercent, 51, 65)
        number(rule.shortPercent, 35, 49)
        require(rule.shortPercent + rule.longPercent == 100, INVALID)
        number(rule.floorBps, 0, 10)
        number(rule.comparisonBps, 10, 10)
        number(rule.maxPositions, 1, 1)
        if rule.id == "conservative":
            require(rule == BASELINE, "原保守对照不可更改")
        return rule

    @property
    def compatible(self):
        return semver(self.minApp) <= semver(APP) < semver(self.maxAppExclusive)

    @property
    def digest(self):
        return sha(encode(asdict(self)))

    def entry(self):
        return {"rule": asdict(self), "digest": self.digest, "bytes": len(encode(asdict(self)))}

    @classmethod
    def checked(cls, entry):
        fields(entry, "rule", "digest", "bytes")
        rule = cls.parse(entry["rule"])
        number(entry["bytes"], 1, MAX_PACK)
        require(entry == rule.entry(), CHANGED)
        return rule


BASELINE = Rule(PACK, "conservative", "1.0.0", ENGINE, "0.5.11", "0.6.0", 180, 55, 45, 10, 10, 1)


def catalog(obj):
    fields(obj, "schema", "revision", "entries")
    require(obj["schema"] == INDEX, "策略目录版本不兼容")
    number(obj["revision"], 1, 999999999)
    entries = obj["entries"]
    require(type(entries) is list and 0 < len(entries) <= LIMIT, INVALID)
    rules = [Rule.checked(entry) for entry in entries]
    require(len({(r.id, r.version) for r in rules}) == len(rules) and BASELINE in rules, INVALID)
    return {rule.digest: rule for rule in rules}


def verify_pack(raw, rule):
    require(rule.compatible, "此策略不适用于当前软件")
    verify_content(raw, rule, signed=False)


def verify_content(raw, rule, *, signed=True):
    """默认只核对签名源包。独立登记的本地规则须先通过软件兼容性检查。"""
    require(len(raw) == rule.entry()["bytes"] and sha(raw) == rule.digest, CHANGED)
    from .portfolio import checked_entry

    require(
        checked_entry({"rule": decode(raw), "digest": sha(raw), "bytes": len(raw)}, signed=signed)
        == rule,
        CHANGED,
    )


@dataclass(frozen=True, slots=True)
class FrozenStrategy:
    """由会话持有，评估时不再读取策略目录、偏好或网络。"""

    rule: "Rule | FiveRule | Parameters"
    positions: int = 1

    def __post_init__(self):
        from .portfolio import Selection

        if self.rule.schema == PACK:
            Rule.checked(self.rule.entry())
            number(self.positions, 1, 1)
        else:
            Selection(self.rule, self.positions)

    @property
    def risk_slots(self):
        from .parameters import Parameters

        # 新参数可收紧执行器的席位上限，预算依旧按本次确认席位分摊。
        return self.positions if type(self.rule) is Parameters or self.rule.maxPositions == 5 else 1

    @property
    def view(self):
        return {
            **self.rule.entry(),
            **({"limit": self.positions} if self.rule.schema != PACK else {}),
        }

    @property
    def identity(self):
        from .parameters import Parameters

        return {
            **({"strategyProtocol": self.rule.schema} if type(self.rule) is Parameters else {}),
            **({"strategyLimit": self.positions} if self.rule.schema != PACK else {}),
            "strategyId": self.rule.id,
            "strategyVersion": self.rule.version,
            "strategySha256": self.rule.digest,
        }

    def compare(self, probability: Decimal, return_bps: Decimal):
        require(
            type(probability) is Decimal
            and probability.is_finite()
            and 0 <= probability <= 1
            and type(return_bps) is Decimal
            and return_bps.is_finite(),
            INVALID,
        )

        def side(rule):
            if probability >= Decimal(rule.longPercent) / 100 and return_bps > rule.floorBps:
                return "long"
            if probability <= Decimal(rule.shortPercent) / 100 and return_bps < -rule.floorBps:
                return "short"
            return "flat"

        return side(self.rule), side(BASELINE)
