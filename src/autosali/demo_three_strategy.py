"""AutoSali 独立模拟探索规则。权重包没有交易权限，用户必须另行确认此规则。"""

from decimal import Decimal

from .demo_three import COST, PIN
from .updates.payload import sha

OLD_RULE = "autosali.3m.explore.v1"
OLD_CONTRACT = sha(
    (OLD_RULE + "/" + PIN + "/OKX-demo/BTC/55-45/same-sign/min-ioc/taker-5bp/180s").encode()
)


V2_RULE = "autosali.3m.explore.v2"
V2_CONTRACT = sha(
    (
        V2_RULE + "/" + PIN + "/OKX-demo/USDT-SWAP/extrapolation/55-45/min-ioc/one/taker-5bp/180s"
    ).encode()
)


RULE = "autosali.3m.explore.v3"
CONTRACT = sha(
    (
        RULE
        + "/"
        + PIN
        + "/OKX-demo/USDT-SWAP/extrapolation/55-45/min-ioc/max3/gross25pct/isolated-net/taker-5bp/180s"
    ).encode()
)


def direction(p, r, *, comparison=False):
    floor = COST if comparison else 0
    if p >= Decimal(".55") and r > floor:
        return "long"
    if p <= Decimal(".45") and r < -floor:
        return "short"
    return "flat"


# 组合 v3 的行情与硬风险独立于方向规则。目录 v1 只允许进一步收紧至一仓。
CATALOG_RULE = "autosali.3m.catalog.v1"
CATALOG = sha(
    (CATALOG_RULE + "/" + CONTRACT + "/autosali.direction.3m.v1/max1/explicit-digest").encode()
)


def frozen_fields(frozen):
    rule = frozen.rule
    return dict(
        **frozen.identity,
        strategyLong=rule.longPercent,
        strategyShort=rule.shortPercent,
        strategyFloor=rule.floorBps,
        strategyLimit=rule.maxPositions,
        strategyMin=rule.minApp,
        strategyMax=rule.maxAppExclusive,
    )


def from_fields(row):
    from .strategies.contract import ENGINE, PACK, FrozenStrategy, Rule, require

    rule = Rule.parse(
        {
            "schema": PACK,
            "id": row["strategyId"],
            "version": row["strategyVersion"],
            "engine": ENGINE,
            "minApp": row["strategyMin"],
            "maxAppExclusive": row["strategyMax"],
            "horizonSeconds": 180,
            "longPercent": row["strategyLong"],
            "shortPercent": row["strategyShort"],
            "floorBps": row["strategyFloor"],
            "comparisonBps": 10,
            "maxPositions": row["strategyLimit"],
        }
    )
    require(rule.digest == row["strategySha256"], "策略摘要不一致")
    return FrozenStrategy(rule)
