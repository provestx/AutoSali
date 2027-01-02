"""官方模拟探索授权。只读两个独立来源的固定摘要，不提供下单接口。"""

from dataclasses import dataclass
from decimal import Decimal as D

from autosali.demo_scan import _catalog, unambiguous
from autosali.okx.notices import banned_at
from autosali.okx.products import intersection
from autosali.okx.reviews import quarantined
from autosali.strategies.contract import encode
from autosali.strategies.explore_review import Review
from autosali.strategies.inventory import InventoryRule
from autosali.strategies.modules import CASH, DEFAULT, SCOPE, resolve, valid_levels
from autosali.updates.payload import decode, fields, require, sha, trusted

SCHEMA = "okx-demo.explore.v1"
BASE = {"explore.open", "size.elastic"}
FIXED = ["explore.open", "review.continuous", "size.fixed"]
CONFIRMED = ["confirm.1800", *FIXED]
ADD = "explore.add"
ERROR = "缺少独立探索授权或已超出确认范围"


@dataclass(frozen=True)
class Window:
    module: object
    manifest: str
    model: str
    target: int
    seats: int
    gross_bps: int
    loss_bps: int
    adds: int
    pin: str
    review: Review | None = None
    until: int = 0
    inventory: InventoryRule | None = None
    levels: tuple[int, ...] = (1,)


def fixed_limits(levels, target, review, gross, deficit):
    """兼容已有一倍授权。多倍仅改变逐仓保证金，不能扩大名义风险。"""
    return valid_levels(levels) and (
        levels == [1]
        or (target <= 80 and review.perSymbolBps <= 80 and gross <= 400 and deficit <= 60)
    )


def bind(material, registry, grants, target, choice, *, confirmation, model, strategy, revoked):
    """model、strategy 分别传入 (规范正文, 独立可信摘要)。离线固定输入不能升为执行授权。"""
    module = resolve(material, registry, grants, target).get(choice["module"])
    require(
        module
        and module.engine == "directional.v1"
        and choice == module.frozen(DEFAULT if module.fixed else CASH),
        ERROR,
    )
    fields(
        confirmation, "scope", "budget", "fullBudget", "seats", "modelPin", "strategyPin", "target"
    )
    seats = confirmation["seats"]
    require(
        confirmation["scope"] == SCOPE
        and confirmation["budget"] == SCHEMA
        and confirmation["fullBudget"] is (not module.fixed)
        and type(confirmation["target"]) is int
        and confirmation["target"] == target
        and type(target) is int
        and material.binding.grid.accepts(target)
        and type(seats) is int
        and 1 <= seats <= module.rule.maxPositions
        and seats <= material.binding.seats,
        ERROR,
    )
    end = material.binding.grid.next(target)
    require(end < min(module.until, material.binding.until), ERROR)
    blocked = set(revoked) | set(registry["revoked"]) | set(grants["revoked"])
    caps = []
    for role, (raw, pin), parent in (
        ("model", model, module.grant),
        ("strategy", strategy, module.key),
    ):
        trusted(raw, pin)
        item = decode(raw)
        fields(
            item,
            "schema",
            "scope",
            "issuer",
            "parent",
            "first",
            "until",
            "operations",
            "maxGrossBps",
            "maxDeficitBps",
            "maxAdds",
            *(
                ["existingIsolatedLeverage"]
                if role == "strategy" and module.fixed and "existingIsolatedLeverage" in item
                else []
            ),
            *(["inventory"] if "inventory" in item else []),
            *(["review"] if role == "strategy" and "review" in item else []),
        )
        require(
            encode(item) == raw
            and pin == confirmation[role + "Pin"]
            and pin not in blocked
            and item["schema"] == SCHEMA
            and item["scope"] == SCOPE
            and item["issuer"] == role
            and item["parent"] == parent
            and all(
                type(item[k]) is int
                for k in ("first", "until", "maxGrossBps", "maxDeficitBps", "maxAdds")
            )
            and 0 < item["first"] <= target < end < item["until"]
            and 1 <= item["maxGrossBps"] <= 10000
            and 0 <= item["maxDeficitBps"] <= 10000
            and item["maxAdds"] in (0, 1, 2, 4)
            and item["operations"]
            == (
                CONFIRMED
                if module.confirm
                else FIXED
                if module.fixed
                else sorted(BASE | ({ADD} if item["maxAdds"] else set()))
            ),
            ERROR,
        )
        caps.append(item)

    def limit(key):
        return min(c[key] for c in caps)

    model_adds, strategy_adds = (item["maxAdds"] for item in caps)
    levels = caps[1].get("existingIsolatedLeverage", [1])
    require(valid_levels(levels), ERROR)
    if module.fixed:
        require(
            model_adds == strategy_adds == 0
            and "review" in caps[1]
            and fixed_limits(
                levels,
                module.rule.targetBps,
                Review.parse(caps[1]["review"]),
                limit("maxGrossBps"),
                limit("maxDeficitBps"),
            )
            and all("inventory" not in c for c in caps)
            and module.rule.targetBps
            <= min(limit("maxGrossBps"), Review.parse(caps[1]["review"]).perSymbolBps),
            ERROR,
        )
    inventory = None
    if any("inventory" in c for c in caps):
        a, b = (InventoryRule.parse(c["inventory"]) for c in caps)
        require(
            a == b
            and "review" in caps[1]
            and model_adds == strategy_adds
            and a.maintainBps <= limit("maxGrossBps"),
            ERROR,
        )
        inventory = a
    return Window(
        module,
        material.digest,
        material.entries[1]["artifactSha256"],
        target,
        seats,
        limit("maxGrossBps"),
        limit("maxDeficitBps"),
        limit("maxAdds") if model_adds == strategy_adds else 0,
        sha(encode([choice, {k: v for k, v in confirmation.items() if k != "target"}])),
        Review.parse(caps[1]["review"]) if "review" in caps[1] else None,
        min(limit("until"), module.until, material.binding.until),
        inventory,
        tuple(levels),
    )


def pool(ranked, feature_rows, demo_rows, account_rows, *, at, target, limit):
    """先求模拟站与专户交集，再按原排序补位。参考特征仍用原行情，不改模型截面。"""
    require(
        type(at) is type(target) is int
        and 0 <= target - at < 60000
        and type(limit) is int
        and limit > 0,
        "目录不属于当前冻结窗口",
    )

    def read(rows):
        unique = unambiguous(rows)
        catalog = _catalog(unique, at)[0]
        for row in unique:
            name = row["instId"]
            if name in catalog.products and any(
                row.get(k, name[:-5]) != name[:-5] for k in ("uly", "instFamily")
            ):
                catalog.exclude(name, "合约标的或系列不符")
        return catalog

    feature, demo, account = map(read, (feature_rows, demo_rows, account_rows))
    common = intersection(demo, account, set(banned_at(at) | quarantined(at)))
    accepted, gaps = {}, {}
    for name in dict.fromkeys(ranked):
        if name not in common.products:
            gaps[name] = common.excluded.get(name, "模拟清单缺失或重复")
        elif name not in feature.products:
            gaps[name] = "行情合约缺失或规格不符"
        elif feature.products[name].contract_value != common.products[name].contract_value:
            gaps[name] = "面值不一致"
        elif len(accepted) < limit:
            accepted[name] = common.products[name]
        else:
            gaps[name] = "候补"
    return accepted, gaps


def margin_ceiling(seats, leverage, gross_bps=10000):
    """仅容量上界，不作为回放实绩。按每席同一杠杆估计。"""
    from autosali.demo_portfolio import ENTRY_FACTOR, GROSS

    require(
        type(seats) is type(leverage) is type(gross_bps) is int
        and 1 <= seats <= 5
        and 1 <= leverage <= 10
        and 1 <= gross_bps <= 10000
    )
    return min(D(gross_bps) / 10000, ENTRY_FACTOR * min(1, GROSS * seats)) / leverage


def negotiate(material, registry, grants, module, target, strategies, models):
    """只从独立验签目录选取当前有效的唯一一对。摘要与实际席位分别在确认记录中冻结。"""
    try:
        revoked = set(strategies["revoked"] + models["revoked"])

        def select(doc, parent):
            rows = [
                encode(item)
                for item in doc["entries"]
                if item["parent"] == parent
                and (item["operations"] == CONFIRMED) == module.confirm
                and (item["operations"] == FIXED) == (module.fixed and not module.confirm)
                and item["first"] <= target < item["until"]
                and sha(encode(item)) not in revoked
            ]
            require(len(rows) == 1, ERROR)
            return rows[0], sha(rows[0])

        strategy = select(strategies, module.key)
        model = select(models, module.grant)
        confirmation = {
            "scope": SCOPE,
            "budget": SCHEMA,
            "fullBudget": not module.fixed,
            "seats": min(module.rule.maxPositions, material.binding.seats) if module.fixed else 1,
            "target": target,
            "modelPin": model[1],
            "strategyPin": strategy[1],
        }
        return bind(
            material,
            registry,
            grants,
            target,
            module.frozen(DEFAULT if module.fixed else CASH),
            confirmation=confirmation,
            strategy=strategy,
            model=model,
            revoked=revoked,
        )
    except (ValueError, TypeError, KeyError, ArithmeticError):
        return None
