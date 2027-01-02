"""AutoSali 独立模拟探索规则。权重包没有交易权限，用户必须另行确认此规则。"""

from decimal import Decimal, localcontext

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


# 显式确认的附加契约只覆盖 min-ioc 张数。未确认时原契约逐字节保持。
SIZING = sha(
    b"autosali.3m.sizing.v1/OKX-demo/replace-min-ioc/USDT-equity/5-10-15-20-25/equal-slots/depth-tier-lot/gross25-margin25/reserve30"
)


# 独立预算契约替代原组合名义 25% 限额。方向、保护、风险、杠杆与策略文件保持冻结。
CASH = sha(
    b"autosali.3m.cash.v2/OKX-demo/USDT-available/isolated/equal-slots/worst-pending/dynamic-cost/entry10bp/exit30bp/individual25/gross100/no-add"
)
FULL = -1  # 仅程序内部使用。跨进程和账本使用 fullBudget 与独立摘要，不能编码为名义百分比。


def target_of(row):
    return FULL if row.get("fullBudget") is True else row.get("notionalPercent", 0)


def sizing_fields(target):
    if target == FULL:
        return {"fullBudget": True, "notionalPercent": 0, "sizingSha256": CASH}
    return {"notionalPercent": target, **({"sizingSha256": SIZING} if target else {})}


REVIEW = sha(
    b"autosali.3m.review.v1/okx-demo/same-plan/new-180s/full-protection/no-add/max10/grace30s/fee5/spread10/exit-slip10/flat-first"
)


COST_REVIEW = sha(
    b"autosali.3m.review.v2/okx-demo/v1-safety/fee-book/entry-roundtrip/impact1bp-side/buffer2bp/hold48pct-minus2bp-max2/strong52pct/keep-seat"
)
TRIAL_REVIEW = sha(
    b"autosali.3m.review.v3/okx-demo/v2-hold/empty-seat-direction/closed-slot360s-other-new-window-net-positive/same360s"
)
DYNAMIC_REVIEW = sha(
    b"autosali.3m.review.v4/okx-demo/v2-hold/free-seat-direction/symbol-post-flat/new-window/net-improvement-or-two-net-signals"
)
COST_POLICIES = (COST_REVIEW, TRIAL_REVIEW, DYNAMIC_REVIEW)
REVIEWS = (REVIEW, *COST_POLICIES)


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


MULTI_RULE = "autosali.3m.catalog.v2"
MULTI = sha(
    (MULTI_RULE + "/" + CONTRACT + "/autosali.direction.3m.v2/limit1-3/explicit-digest").encode()
)
FIVE_RULE = "autosali.3m.catalog.v3"
FIVE = sha(
    (FIVE_RULE + "/" + CONTRACT + "/autosali.direction.3m.v3/limit1-5/explicit-digest").encode()
)
EXIT_RULE = "autosali.3m.catalog.v4"
EXITS = sha(
    (
        EXIT_RULE
        + "/"
        + CONTRACT
        + "/autosali.direction.3m.v4/limit1-5/explicit-digest/average-mark-bps/inclusive/reduce-only"
    ).encode()
)
PARAMETER_RULE = "autosali.3m.parameters.v1"
PARAMETERS = sha((PARAMETER_RULE + "/" + EXITS + "/isolated-net-no-add-reduce-only.v1").encode())
CATALOGS = (CATALOG, MULTI, FIVE, EXITS, PARAMETERS)
NAMES = {
    PARAMETERS: PARAMETER_RULE,
    EXITS: EXIT_RULE,
    FIVE: FIVE_RULE,
    MULTI: MULTI_RULE,
    CATALOG: CATALOG_RULE,
}


def exit_signal(frozen, net, average, mark):
    """成交均价到标记价的方向收益，含边界，不按杠杆放大，也不抵扣费用。"""
    from .strategies.contract import require
    from .strategies.intent import Policy
    from .strategies.parameters import Parameters
    from .strategies.portfolio import ExitRule

    if not frozen or not isinstance(frozen.rule, (ExitRule, Parameters, Policy)):
        return None
    require(
        all(type(x) is Decimal and x.is_finite() for x in (net, average, mark))
        and net != 0
        and average > 0
        and mark > 0,
        "无法核实止盈止损参考价",
    )
    # 接口允许整数及小数各 32 位，不能让默认精度把未触线的价格舍入为已触线。
    with localcontext() as ctx:
        ctx.prec = 72
        move = (mark - average) * (10000 if net > 0 else -10000)
        # 常规限额探索按格复评。独立的 normal / backup 保护仍由账户层执行。
        if getattr(frozen, "bounded", None) is not None:
            return None
        inventory = getattr(getattr(frozen, "exploration", None), "inventory", None)
        if move <= -average * (inventory.stopBps if inventory else frozen.rule.stopLossBps):
            return "strategy_stop"
        if move >= average * (inventory.takeBps if inventory else frozen.rule.takeProfitBps):
            return "strategy_profit"
    return None


def execution(frozen):
    from .strategies.parameters import Parameters
    from .strategies.portfolio import ExitRule

    if type(frozen.rule) is Parameters:
        return PARAMETERS
    if isinstance(frozen.rule, ExitRule):
        return EXITS
    return {1: CATALOG, 3: MULTI, 5: FIVE}[frozen.rule.maxPositions]


def frozen_fields(frozen):
    rule = frozen.rule
    if execution(frozen) == PARAMETERS:
        return dict(
            **frozen.identity,
            strategyLongProbBps=rule.longProbBps,
            strategyShortProbBps=rule.shortProbBps,
            strategyFloor=rule.floorBps,
            strategyTakeProfitBps=rule.takeProfitBps,
            strategyStopLossBps=rule.stopLossBps,
            strategyMinProtocol=rule.minProtocol,
            strategyBeforeProtocol=rule.beforeProtocol,
            strategyCap=rule.maxPositions,
        )
    return dict(
        **{"strategyLimit": frozen.positions, **frozen.identity},
        **(
            {"strategyLongProbBps": rule.longProbBps, "strategyShortProbBps": rule.shortProbBps}
            if rule.maxPositions == 5
            else {"strategyLong": rule.longPercent, "strategyShort": rule.shortPercent}
        ),
        **(
            {"strategyTakeProfitBps": rule.takeProfitBps, "strategyStopLossBps": rule.stopLossBps}
            if execution(frozen) == EXITS
            else {}
        ),
        strategyFloor=rule.floorBps,
        strategyMin=rule.minApp,
        strategyMax=rule.maxAppExclusive,
    )


def from_fields(row):
    from .strategies.contract import ENGINE, PACK, FrozenStrategy, Rule, require
    from .strategies.portfolio import (
        ENGINE_V2,
        EXIT_PRESETS,
        FIVE_PRESETS,
        PACK_V2,
        PRESETS,
        PROFILES,
        ExitRule,
    )

    if "strategyProtocol" in row:
        from .strategies.parameters import Parameters

        require(
            {
                "strategyId",
                "strategyVersion",
                "strategyMinProtocol",
                "strategyBeforeProtocol",
                "strategyLongProbBps",
                "strategyShortProbBps",
                "strategyFloor",
                "strategyCap",
                "strategyTakeProfitBps",
                "strategyStopLossBps",
                "strategyLimit",
            }
            <= row.keys(),
            "策略参数快照不完整",
        )
        plan = Parameters(
            id=row["strategyId"],
            version=row["strategyVersion"],
            minProtocol=row["strategyMinProtocol"],
            beforeProtocol=row["strategyBeforeProtocol"],
            longProbBps=row["strategyLongProbBps"],
            shortProbBps=row["strategyShortProbBps"],
            floorBps=row["strategyFloor"],
            maxPositions=row["strategyCap"],
            takeProfitBps=row["strategyTakeProfitBps"],
            stopLossBps=row["strategyStopLossBps"],
        )
        frozen = FrozenStrategy(plan, row["strategyLimit"])
        require(
            row.get("experimentSha256", PARAMETERS) == PARAMETERS
            and not {"strategyLong", "strategyShort", "strategyMin", "strategyMax"} & row.keys()
            and all(
                type(row.get(k)) is type(v) and row.get(k) == v
                for k, v in frozen_fields(frozen).items()
            ),
            "策略协议、摘要或风险参数不一致",
        )
        return frozen
    require(
        row.get("experimentSha256") != PARAMETERS
        and not {"strategyMinProtocol", "strategyBeforeProtocol", "strategyCap"} & row.keys(),
        "缺少策略协议",
    )
    plan = PROFILES.get(row["strategySha256"]) or next(
        (r for r in (*FIVE_PRESETS, *EXIT_PRESETS) if row["strategySha256"] == r.digest), None
    )
    if not isinstance(plan, ExitRule):
        require(
            "strategyTakeProfitBps" not in row and "strategyStopLossBps" not in row,
            "策略退出条件不符",
        )
    if plan is not None:
        frozen = FrozenStrategy(plan, row["strategyLimit"])
        require(
            row.get("experimentSha256", execution(frozen)) == execution(frozen)
            and all(
                type(row.get(k)) is type(v) and row.get(k) == v
                for k, v in frozen_fields(frozen).items()
            )
            and "strategyLong" not in row
            and "strategyShort" not in row,
            "五币规则或额度不一致",
        )
        return frozen
    require(
        row.get("experimentSha256") not in (FIVE, EXITS)
        and "strategyLongProbBps" not in row
        and "strategyShortProbBps" not in row,
        "策略版本不符",
    )

    multi = any(row["strategySha256"] == p.digest for p in PRESETS)
    if "experimentSha256" in row:
        multi = row["experimentSha256"] == MULTI
        require(row["experimentSha256"] in CATALOGS, "策略用途不符")
    rule = Rule(
        schema=PACK_V2 if multi else PACK,
        id=row["strategyId"],
        version=row["strategyVersion"],
        engine=ENGINE_V2 if multi else ENGINE,
        minApp=row["strategyMin"],
        maxAppExclusive=row["strategyMax"],
        horizonSeconds=180,
        longPercent=row["strategyLong"],
        shortPercent=row["strategyShort"],
        floorBps=row["strategyFloor"],
        comparisonBps=10,
        maxPositions=3 if multi else 1,
    )
    require(rule.digest == row["strategySha256"], "策略摘要不一致")
    return FrozenStrategy(rule, row["strategyLimit"])
