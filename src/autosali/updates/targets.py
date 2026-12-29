"""预装 BCD 预测运行时的目标路由。静态签名名单不能升级为开放路由。"""

import re

from .payload import fields, require
from .research_replay import BTC, ETH

SINGLE = "provmo.bcd.demo.v1"
ROUTED = "provmo.bcd.targets.v1"
DYNAMIC = "provmo.bcd.dynamic.v1"
READERS = {SINGLE: 2, ROUTED: 3, DYNAMIC: 4}
UNIVERSE = "okx-demo-linear-usdt-swaps"
RENEWABLE = "provmo.simulation.bcd.index.v5"
RENEWAL = {
    "schema": "provmo.weight-renewal.v1",
    "channel": "okx-demo-900",
    "activation": "next-uncovered-target",
    "scope": "observation-and-new-sessions",
    "running_session": False,
}


def renewal(index):
    """只有签名的 v5 索引和内包同时声明新时格使用权，才能自动接续。"""
    approved = index.get("schema") == RENEWABLE
    require(index["auto_install"] is approved, "索引未按协议声明安装权限")
    if approved:
        renewal_contract(index.get("renewal"))
    else:
        require("renewal" not in index, "旧格式不得额外申请接续权限")
    return approved


def renewal_contract(value):
    require(
        value == RENEWAL and value["running_session"] is False,
        "权重接续声明不符，拒绝切换运行中会话",
    )


META = (
    "instId",
    "ctType",
    "ctVal",
    "ctValCcy",
    "ctMult",
    "settleCcy",
    "state",
    "lotSz",
    "minSz",
    "tickSz",
)
BAD_ROUTE = "模型未授权目标币、外推标记或合约规格不符"
BAD_POLICY = "模型的候选范围、席位、特征来源或权限声明与本机能力不符"


def instrument(spec, symbol):
    fields(spec, *META)
    require(
        type(symbol) is str
        and re.fullmatch("[A-Z0-9]{1,32}-USDT-SWAP", symbol)
        and spec["instId"] == symbol
        and spec["ctType"] == "linear"
        and spec["ctValCcy"] == symbol.split("-")[0]
        and spec["ctMult"] == "1"
        and spec["settleCcy"] == "USDT"
        and spec["state"] == "live",
        BAD_ROUTE,
    )
    for name in ("ctVal", "lotSz", "minSz", "tickSz"):
        value = spec[name]
        require(
            type(value) is str
            and len(value) <= 40
            and re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", value)
            and 0 < float(value) < 1e18,
            BAD_ROUTE,
        )
    return spec


def validate_routes(m, model):
    runtime = m["runtime"]
    if runtime == SINGLE:
        return
    require(m["native_symbol"] == BTC, BAD_ROUTE)
    if runtime == DYNAMIC:
        p = m["target_policy"]
        require(
            not {"routes", "eligible_symbols"}.intersection(m)
            and p["schema"] == "provmo.okx.dynamic.v1"
            and p["universe"] == UNIVERSE
            and p["native_symbol"] == BTC
            and p["other_targets"] == "experimental-extrapolation"
            and p["instrument_fields"] == list(META)
            and p["catalog_schema"] == "provmo.okx.demo.catalog.v1"
            and p["catalog_max_age_ms"] == 900000
            and p["candidate_limit"] is None
            and p["account_eligibility_required_by_host"] is True
            and p["six_coin_mask_is_universe"] is False
            and p["maximum_seats"] == 5
            and p["horizon_seconds"] == m["horizon_seconds"]
            and p["orders_allowed"] is p["real_money"] is False,
            BAD_POLICY,
        )
        return
    routes = m["routes"]
    require(
        m["maximum_seats"] == 5
        and model["expires"] == m["valid_until_ms"]
        and routes == model["routes"]
        and 1 <= len(routes) <= 32
        and BTC in routes
        and sorted(m["eligible_symbols"]) == sorted(routes),
        BAD_ROUTE,
    )
    for name, row in routes.items():
        fields(row, "instrument", "enabled", "experimental", "extrapolated", "peer")
        instrument(row["instrument"], name)
        require(
            row["enabled"] is True
            and row["experimental"] is row["extrapolated"] is (name != BTC)
            and row["peer"] == (BTC if name == ETH else ETH),
            BAD_ROUTE,
        )


def route(meta, req):
    name = req["primary"]["symbol"]
    if meta.get("runtime") not in (ROUTED, DYNAMIC):
        require(name == BTC, BAD_ROUTE)
        return name, None
    paths = meta.get("routes")
    if paths is not None:
        require(name in paths and paths[name]["enabled"] is True, BAD_ROUTE)
    if name == BTC:
        return name, paths[name]["instrument"] if paths is not None else None
    require(req.get("extrapolate") is True, BAD_ROUTE)
    spec = instrument(req["instrument"], name)
    require(paths is None or spec == paths[name]["instrument"], BAD_ROUTE)
    return name, spec
