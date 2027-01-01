"""固定连续窗口。只统计已对账实仓，不将盘口、计划或未决金额当作保证金。"""

from decimal import Decimal as D
from statistics import median

from .abi.contracts import Grid
from .abi.explore import SCHEMA
from .okx.wire import check_symbol, number
from .updates.payload import decode, fields, require, trusted


def report(raw, pin, *, start, stop, step):
    trusted(raw, pin)
    data = decode(raw)
    fields(data, "source", "scope", "budget", "firstFillMs", "rows")
    opened = data["firstFillMs"]
    source = data["source"]
    require(
        source in ("replay", "demo-reconciled", "fixture")
        and data["scope"] == "okx-demo"
        and data["budget"] in (SCHEMA, "strategy.default")
    )
    require(
        type(step) is int
        and step % 1000 == 0
        and Grid(step // 1000).accepts(start)
        and type(stop) is int
        and stop > start + step
        and (stop - start) % step == 0
        and type(data["rows"]) is list
        and len(data["rows"]) == (stop - start) // step,
        "区间不完整或样本不足",
    )
    require(opened is None or (type(opened) is int and start <= opened < stop))
    rows = []
    ratios = []
    first = hit = None
    total = D(0)
    fees = funding = loss = D(0)
    for t, r in zip(range(start, stop, step), data["rows"], strict=True):
        fields(
            r,
            "at",
            "reconciled",
            "equity",
            "available",
            "exitReserve",
            "pendingReserve",
            "positions",
            "fees",
            "fundingCost",
            "realizedGross",
            "reason",
        )
        require(
            type(r["at"]) is int
            and r["at"] == t
            and r["reconciled"] is True
            and type(r["positions"]) is list
            and len(r["positions"]) <= 5
            and type(r["reason"]) is str,
            "回放缺格或专户未核清",
        )
        eq = number(r["equity"], positive=True)
        available = number(r["available"])
        reserve = number(r["exitReserve"]) + number(r["pendingReserve"])
        margin = gross = D(0)
        leverage = {}
        for p in r["positions"]:
            fields(p, "instId", "margin", "leverage", "notional", "mode", "protected")
            name = check_symbol(p["instId"])
            require(
                name not in leverage
                and p["mode"] == "isolated"
                and p["protected"] is True
                and type(p["leverage"]) is int
                and 1 <= p["leverage"] <= 10
            )
            leverage[name] = p["leverage"]
            margin += number(p["margin"], positive=True)
            gross += number(p["notional"], positive=True)
        if gross:
            require(
                opened is not None and opened <= t and number(r["exitReserve"], positive=True) > 0
            )
        ratio = margin / eq
        ratios.append(ratio)
        fee = number(r["fees"], signed=True)
        funding_delta = number(r["fundingCost"], signed=True)
        pnl = number(r["realizedGross"], signed=True) - fee - funding_delta
        total += pnl
        fees += fee
        funding += funding_delta
        loss += max(D(0), -pnl)
        if first is None and gross:
            first = t
        if hit is None and ratio >= D(".8"):
            hit = t
        rows.append(
            dict(
                r,
                margin=str(margin),
                grossNotional=str(gross),
                leverage=leverage,
                riskAvailable=str(max(D(0), available - reserve)),
                ratio=str(ratio),
                net=str(pnl),
            )
        )
    return {
        "source": source,
        "budget": data["budget"],
        "pin": pin,
        "rows": rows,
        "mean": str(sum(ratios) / len(rows)),
        "median": str(median(ratios)),
        "occupiedFraction": str(D(sum(v > 0 for v in ratios)) / len(rows)),
        "fraction80": str(D(sum(v >= D(".8") for v in ratios)) / len(rows)),
        "firstFillMs": opened,
        "firstOccupiedMs": first,
        "first80Ms": hit,
        "elapsedMs": None if hit is None else hit - opened,
        "realizedNet": str(total),
        "negativeWindowsUSDT": str(loss),
        "fees": str(fees),
        "fundingCost": str(funding),
    }
