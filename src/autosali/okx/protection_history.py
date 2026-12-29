"""保护单历史只读取证。空仓只允许发起查询，不能替代原单、子单和成交。"""

import re

from .account import AccountCheck
from .contracts import identifier
from .wire import Endpoint, Rejected, check_symbol, number, timestamp


def _require(ok, field):
    if not ok:
        raise AccountCheck("history_" + field)


def _single(rows, field):
    _require(isinstance(rows, list) and bool(rows), field + "_missing")
    _require(len(rows) == 1 and isinstance(rows[0], dict), field + "_rows")
    return rows[0]


def _amount(row, key, code):
    try:
        return number(row.get(key), positive=True)
    except Rejected:
        raise AccountCheck("history_" + code) from None


def _at(row, key, code):
    try:
        return timestamp(row.get(key))
    except Rejected:
        raise AccountCheck("history_" + code) from None


def _id(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[1-9][0-9]{0,31}", value))


def _match(row, expected, prefix):
    for key, value in expected.items():
        _require(row.get(key) == value, prefix + "_" + key.lower())


def _child_id(stop):
    children = stop.get("ordIdList")
    latest = stop.get("ordId")
    # OKX 已弃用的 ordId 只能用于检索。缺少列表时还须由子单反向证明 algoId。
    if children is None or children == []:
        _require(_id(latest) and _id(stop.get("algoId")), "children")
        return latest, True
    _require(isinstance(children, list) and len(children) == 1 and _id(children[0]), "children")
    _require(latest in (None, "", children[0]), "child_conflict")
    return children[0], False


def prove(holding, reader, fills_for, known):
    """只读核对单个净仓的全量止损。拆单或部分终态不能按一笔全平记账。"""
    key = identifier(holding["clOrdId"])
    symbol = check_symbol(holding["instId"])
    qty = number(holding["net"], signed=True)
    _require(bool(qty), "net")
    common = {
        "instType": "SWAP",
        "instId": symbol,
        "tdMode": "isolated",
        "posSide": "net",
        "side": "sell" if qty > 0 else "buy",
        "reduceOnly": "true",
    }
    stop = _single(reader.get(Endpoint.ALGO, algoClOrdId=key), "stop")
    _match(stop, {"instType": "SWAP", "instId": symbol, "algoClOrdId": key}, "stop")
    state = stop.get("state")
    _require(state != "canceled", "canceled")
    _require(state not in ("order_failed", "partially_failed"), "failed")
    _require(state not in ("live", "pause", "partially_effective"), "pending")
    _require(state == "effective", "state")
    _match(
        stop,
        dict(
            **common, ordType="conditional", actualSide="sl", slTriggerPxType="mark", slOrdPx="-1"
        ),
        "stop",
    )
    # 仅在明确已生效且后续逐笔证据全部通过时兼容字符串零。零本身不是成功证据。
    _require(stop.get("failCode") in (None, "", "0"), "failcode")
    trigger = _at(stop, "triggerTime", "trigger")
    _require(holding["openedAt"] <= trigger <= reader.server_ms(), "trigger")
    _require(
        _amount(stop, "slTriggerPx", "price") == number(holding["backup"], positive=True),
        "price",
    )
    _require(_amount(stop, "actualSz", "size") == abs(qty), "size")
    oid, reverse = _child_id(stop)
    _require(oid not in known, "used")
    child = _single(reader.get(Endpoint.ORDER, instId=symbol, ordId=oid), "order")
    _match(child, dict(**common, ordId=oid, ordType="market", state="filled"), "order")
    if reverse or stop.get("failCode") == "0" or child.get("algoId") not in (None, ""):
        _require(_id(child.get("algoId")) and child["algoId"] == stop.get("algoId"), "parent")
    if child.get("algoClOrdId") not in (None, ""):
        _require(child["algoClOrdId"] == key, "client")
    _require(_amount(child, "sz", "order_sz") == abs(qty), "order_sz")
    _require(_amount(child, "accFillSz", "filled") == abs(qty), "filled")
    updated = _at(child, "uTime", "updated")
    _require(trigger <= updated <= reader.server_ms(), "updated")
    fills = fills_for(symbol, oid)
    _require(bool(fills), "fills_missing")
    total = 0
    seen = set()
    for fill in fills:
        _require(fill.get("instId") == symbol and fill.get("ordId") == oid, "fill_order")
        tid = fill.get("tradeId")
        _require(_id(tid) and tid not in seen, "trade")
        seen.add(tid)
        _require(fill.get("side") == common["side"], "fill_side")
        _require((fill.get("clOrdId") or "") == (child.get("clOrdId") or ""), "fill_client")
        _require(trigger <= _at(fill, "fillTime", "fill_time") <= updated, "fill_time")
        total += _amount(fill, "fillSz", "fill_size")
    _require(total == abs(qty), "total")
    return child, fills
