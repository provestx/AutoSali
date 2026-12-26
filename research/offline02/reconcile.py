"""Second accounting path, from reported fills and mark changes rather than cash."""

import csv
import gzip
import math
from itertools import groupby

from audit import prices, read_funding
from common import DAY, INPUTS, ROOT, H, bounds, cohort, js, require
from engine import CAPITAL, COSTS, NOTIONAL, PARTICIPATION, WINDOW
from summary import load


def equal(observed, expected, context):
    require(
        math.isclose(float(observed), expected, abs_tol=1e-7, rel_tol=1e-12),
        (context, observed, expected),
    )


def reprice(rows, cost, base):
    equity = peak = CAPITAL
    last_qty = last_mark = fees = slip = funding = turnover = pnl = drawdown = 0.0
    for r in rows:
        qty = float(r["position"])
        delta = qty - last_qty
        op = float(r["open"])
        mark = float(r["mark_close"])
        funding_cash = last_qty * float(r["rate"]) * float(r["mark_open"])
        if cost.debit_only:
            funding_cash = abs(funding_cash)
        cost_impact = abs(delta) * op * cost.slip_bp / 10000
        execution = op + (cost_impact / delta if delta else 0.0)
        notional = abs(delta) * execution
        commission = notional * cost.fee_bp / 10000
        change = last_qty * (op - last_mark) + qty * (mark - op)
        equity += change - commission - cost_impact - funding_cash
        pnl += change
        peak = max(peak, equity)
        drawdown = min(drawdown, 100 * (equity / peak - 1))
        if base:
            equal(r["equity"], equity, "hourly NAV")
            equal(r["fill"], execution if delta else 0.0, "fill")
            equal(r["fee"], commission, "commission")
            equal(r["slip"], cost_impact, "impact")
            equal(r["funding"], funding_cash, "settlement")
        fees += commission
        slip += cost_impact
        funding += funding_cash
        turnover += notional
        last_qty, last_mark = qty, mark
    return {
        "gross": pnl,
        "fees": fees,
        "slip": slip,
        "funding": funding,
        "turnover": turnover,
        "net_pct": 100 * (equity - CAPITAL) / CAPITAL,
        "dd_pct": drawdown,
    }


def reconcile(folder, part, frozen, root=INPUTS, audit=ROOT / "audit"):
    planned = load(folder / "windows.csv")
    symbols = cohort(root)
    funding = read_funding(audit / part / "funding.csv.gz", part, symbols)
    seen = set()
    current = None
    counts = {
        "hourly_rows": 0,
        "paths": 0,
        "checked_scenarios": 0,
        "zero_row_scenarios": 0,
        "completed_scenarios": 0,
        "open_ended_scenarios": 0,
    }
    with gzip.open(folder / "ledger.csv.gz", "rt") as f:

        def by_key(r):
            return r["symbol"], int(r["window"]), r["method"], int(r["lag"])

        for key, group in groupby(csv.DictReader(f), by_key):
            sym, w, method, lag = key
            if sym != current:
                current = sym
                trades = prices(root, sym, "trade", part)[0]
                marks = prices(root, sym, "mark", part)[0]
            rows = list(group)
            counts["hourly_rows"] += len(rows)
            counts["paths"] += 1
            start = bounds(part)[0] + 2 * DAY + w * WINDOW
            threshold = 0 if method == "sign" else frozen["models"][sym]["median"]
            old = 0.0
            for j, r in enumerate(rows):
                t = int(r["t"])
                require(t == start + j * H and t < start + WINDOW, "timeline")
                bar = trades[t - lag * H]
                x = bar.close / trades[t - (24 + lag) * H].close - 1
                side = 0 if abs(x) <= threshold else (1 if x > 0 else -1)
                equal(r["feature"], x, "feature")
                require(int(r["direction"]) == side, "signal")
                equal(r["open"], trades[t].open, "bar open")
                equal(r["mark_open"], marks[t].open, "mark open")
                equal(r["mark_close"], marks[t].close, "mark close")
                equal(r["rate"], funding[sym].get(t, 0.0), "rate")
                cap = bar.base * PARTICIPATION
                equal(r["capacity"], cap, "capacity")
                delta = float(r["delta"])
                qty = float(r["position"])
                equal(old + delta, qty, "position")
                require(abs(delta) <= cap and old * qty >= 0, "capacity or reversal")
                if old:
                    wanted = -old if j == 119 or old * side <= 0 else 0.0
                elif j == 119 or not side or not bar.base:
                    wanted = 0.0
                else:
                    size = bar.base / bar.contracts
                    wanted = side * int(NOTIONAL / (size * bar.close)) * size
                equal(r["requested"], wanted, "requested size")
                equal(delta, wanted if abs(wanted) <= cap else 0.0, "actual size")
                old = qty
            for scenario, params in COSTS.items():
                if params.lag != lag:
                    continue
                k = (scenario, method, sym, w)
                require(k not in seen, "repeated path")
                seen.add(k)
                expected = planned[scenario, method][sym, w]
                require(expected["hours"] == len(rows), "path length")
                require(
                    expected["fills"] == sum(float(r["delta"]) != 0 for r in rows),
                    "fill count",
                )
                require(
                    expected["rejects"]
                    == sum(r["action"].startswith("reject") for r in rows),
                    "reject count",
                )
                calc = reprice(rows, params, scenario in ("base", "delay"))
                counts["checked_scenarios"] += 1
                if expected["status"] == "ok":
                    require(
                        not old and len(rows) == 120,
                        "open position leaked into NAV report",
                    )
                    for col, value in calc.items():
                        equal(expected[col], value, col)
                    counts["completed_scenarios"] += 1
                elif expected["status"] == "unclosed":
                    require(old and len(rows) == 120, "invalid closing failure")
                    counts["open_ended_scenarios"] += 1
    for (scenario, method), records in planned.items():
        for (symbol, w), item in records.items():
            if (scenario, method, symbol, w) not in seen:
                require(
                    item["hours"] == 0 and item["status"] != "ok", "missing event path"
                )
                counts["zero_row_scenarios"] += 1
    js(folder / "reconciliation.json", counts)
