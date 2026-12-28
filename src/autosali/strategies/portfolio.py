"""独立验证新版三分钟策略数据。v1 的授权与目录语义不变。"""

from dataclasses import asdict, dataclass, replace
from decimal import Decimal

from .contract import (
    APP,
    BASELINE,
    INDEX,
    INVALID,
    LIMIT,
    Rule,
    catalog,
    encode,
    fields,
    number,
    require,
    semver,
    sha,
)

INDEX_V2 = "autosali.strategies.v2"
PACK_V2 = "autosali.strategy.v2"
ENGINE_V2 = "autosali.direction.3m.v2"
ROOT_V2 = "strategies/v2"
PIN_V2 = "AutoSali-Strategies-V2-SHA256"
PRESETS = tuple(
    replace(
        BASELINE,
        id=kind,
        version="2.0.0",
        schema=PACK_V2,
        engine=ENGINE_V2,
        minApp="0.5.14",
        longPercent=long,
        shortPercent=100 - long,
        floorBps=floor,
        maxPositions=3,
    )
    for kind, long, floor in (("conservative", 55, 10), ("balanced", 54, 5), ("explore", 52, 0))
)


INDEX_V3 = "autosali.strategies.v3"
PACK_V3 = "autosali.strategy.v3"
ENGINE_V3 = "autosali.direction.3m.v3"
ROOT_V3 = "strategies/v3"
PIN_V3 = "AutoSali-Strategies-V3-SHA256"


@dataclass(frozen=True, slots=True)
class FiveRule:
    id: str
    longProbBps: int
    shortProbBps: int
    floorBps: int
    schema: str = PACK_V3
    version: str = "3.0.0"
    engine: str = ENGINE_V3
    minApp: str = "0.5.16"
    maxAppExclusive: str = "0.6.0"
    horizonSeconds: int = 180
    comparisonBps: int = 10
    maxPositions: int = 5

    @property
    def longPercent(self):
        return Decimal(self.longProbBps) / 100

    @property
    def shortPercent(self):
        return Decimal(self.shortProbBps) / 100

    @property
    def compatible(self):
        return semver(self.minApp) <= semver(APP) < semver(self.maxAppExclusive)

    @property
    def digest(self):
        return sha(encode(asdict(self)))

    def entry(self):
        return {"rule": asdict(self), "digest": self.digest, "bytes": len(encode(asdict(self)))}


FIVE_PRESETS = tuple(
    FiveRule(k, p, 10000 - p, f)
    for k, p, f in (
        ("conservative", 5500, 10),
        ("balanced", 5400, 5),
        ("explore", 5200, 0),
        ("aggressive", 5050, 0),
    )
)


def check_v3(obj):
    fields(obj, "schema", "revision", "entries")
    require(obj["schema"] == INDEX_V3, INVALID)
    number(obj["revision"], 3, 999999999)
    entries = obj["entries"]
    require(type(entries) is list and len(entries) <= LIMIT, INVALID)
    old = []
    plans = {}
    for item in entries:
        rule = checked_entry(item)
        if rule.schema != PACK_V3:
            old.append(item)
            continue
        require(rule.digest not in plans, INVALID)
        plans[rule.digest] = rule
    require(len(plans) == len(FIVE_PRESETS), INVALID)
    legacy = check_v2({"schema": INDEX_V2, "revision": obj["revision"], "entries": old})
    require(
        not {(r.id, r.version) for r in legacy.values()}
        & {(r.id, r.version) for r in plans.values()},
        INVALID,
    )
    return {**legacy, **plans}


def checked_entry(entry):
    fields(entry, "rule", "digest", "bytes")
    number(entry["bytes"], 1, 1024)
    if type(entry["rule"]) is dict and entry["rule"].get("schema") == PACK_V3:
        for rule in FIVE_PRESETS:
            if encode(entry) == encode(rule.entry()):
                return rule
        require(False, INVALID)
    fields(entry["rule"], *Rule.__annotations__)
    if entry["rule"]["schema"] != PACK_V2:
        return Rule.checked(entry)
    rule = Rule(**entry["rule"])
    require(any(rule.digest == r.digest for r in PRESETS) and entry == rule.entry(), INVALID)
    return rule


def directory(obj):
    require(type(obj) is dict, INVALID)
    if obj.get("schema") == INDEX_V3:
        return check_v3(obj)
    return check_v2(obj) if obj.get("schema") == INDEX_V2 else catalog(obj)


def check_v2(obj):
    fields(obj, "schema", "revision", "entries")
    require(obj["schema"] == INDEX_V2, INVALID)
    number(obj["revision"], 2, 999999999)
    entries = obj["entries"]
    require(type(entries) is list and 0 < len(entries) <= LIMIT, INVALID)
    legacy = []
    plans = {}
    for entry in entries:
        rule = checked_entry(entry)
        require(rule.schema != PACK_V3, INVALID)
        if rule.schema != PACK_V2:
            legacy.append(entry)
            continue
        require(rule.digest not in plans, INVALID)
        plans[rule.digest] = rule
    old = catalog({"schema": INDEX, "revision": obj["revision"], "entries": legacy})
    require(len(plans) == len(PRESETS), INVALID)
    require(
        not any(
            r.id == new.id and r.version == new.version
            for r in old.values()
            for new in plans.values()
        ),
        INVALID,
    )
    return {**old, **plans}


@dataclass(frozen=True, slots=True)
class Selection:
    """用户选择只可收紧目录授权，绑定摘要后整场冻结。"""

    rule: Rule | FiveRule
    positions: int

    def __post_init__(self):
        require(
            any(
                type(self.rule) is type(r) and self.rule.digest == r.digest
                for r in (*PRESETS, *FIVE_PRESETS)
            ),
            INVALID,
        )
        number(self.positions, 1, self.rule.maxPositions)
