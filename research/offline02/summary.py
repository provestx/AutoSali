"""Paired descriptive statistics. Assets on the same clock are resampled together."""

import csv
import math
import random
from collections import Counter, defaultdict
from statistics import fmean

from common import INPUTS, cohort, require, table
from engine import COSTS, METHODS

METRICS = ["gross", "fees", "slip", "funding", "turnover", "net_pct", "dd_pct"]


def percentile(x, q):
    ordered = sorted(x)
    loc = (len(x) - 1) * q
    i = math.floor(loc)
    return ordered[i] + (ordered[math.ceil(loc)] - ordered[i]) * (loc - i)


def interval(cells):
    """Weighted mean per valid pair, resampling 12 adjacent pairs of calendar windows."""
    totals = [(math.fsum(cells.get(i, [])), len(cells.get(i, []))) for i in range(24)]
    if any(not n for total, n in totals):
        return "", ""
    rng = random.Random(20261226)
    res = []
    for _ in range(5000):
        s = n = 0
        for _ in range(12):
            j = rng.randrange(24)
            for k in (j, (j + 1) % 24):
                s += totals[k][0]
                n += totals[k][1]
        res.append(s / n)
    return percentile(res, 0.025), percentile(res, 0.975)


def paired(left, right):
    """Use pairwise complete cells. Never treat missing windows as zero return."""
    good = {
        k
        for k in left.keys() & right.keys()
        if left[k]["status"] == right[k]["status"] == "ok"
    }
    return sorted(good)


def pair_stats(left, right):
    keys = paired(left, right)
    if not keys:
        return [0, 0, 0] + [""] * 10
    diff = {(s, w): right[s, w]["net_pct"] - left[s, w]["net_pct"] for s, w in keys}
    groups = defaultdict(list)
    for (s, w), d in diff.items():
        groups[w].append(d)
    active = [k for k in keys if left[k]["fills"] or right[k]["fills"]]
    means = [
        fmean(d for (s, w), d in diff.items() if s != exclude)
        for exclude in sorted({s for s, w in keys})
        if any(s != exclude for s, w in keys)
    ]
    lo, hi = interval(groups)
    return [
        len(keys),
        len(active),
        sum(fmean(v) > 0 for v in groups.values()),
        fmean(left[k]["net_pct"] for k in keys),
        fmean(right[k]["net_pct"] for k in keys),
        fmean(diff.values()),
        lo,
        hi,
        fmean(diff[k] for k in active) if active else "",
        min(means) if means else "",
        max(means) if means else "",
        fmean(right[k]["dd_pct"] - left[k]["dd_pct"] for k in keys),
        fmean(right[k]["turnover"] - left[k]["turnover"] for k in keys),
    ]


def means(rows):
    valid = [r for r in rows if r["status"] == "ok"]
    reasons = Counter(r["status"] for r in rows)
    return [
        len(rows),
        len(valid),
        reasons["insufficient_train"],
        reasons["unclosed"],
        len(rows) - len(valid) - reasons["insufficient_train"] - reasons["unclosed"],
        sum(r["fills"] == 0 for r in valid),
        sum(r["fills"] for r in valid),
        sum(r["rejects"] for r in valid),
        sum(r["exit_rejects"] for r in valid),
        *[fmean(r[m] for r in valid) if valid else "" for m in METRICS],
        min((r["dd_pct"] for r in valid), default=""),
    ]


def clean(row):
    return [round(v, 10) if isinstance(v, float) else v for v in row]


def load(path):
    by = defaultdict(dict)
    with path.open() as f:
        for r in csv.DictReader(f):
            key = r["symbol"], int(r["window"])
            cells = by[r["scenario"], r["method"]]
            require(key not in cells, "duplicate window")
            for k in ("hours", "fills", "rejects", "exit_rejects", "held_hours"):
                r[k] = int(r[k])
            if r["status"] == "ok":
                require(r["hours"] == 120, "partial marked valid")
                for k in METRICS:
                    r[k] = float(r[k])
            else:
                require(all(r[m] == "" for m in METRICS), "invalid window carries P&L")
            cells[key] = r
    return by


def summarize(folder, root=INPUTS):
    by = load(folder / "windows.csv")
    symbols = cohort(root)
    all_keys = {(s, w) for s in symbols for w in range(24)}
    grouped = []
    compare = []
    instruments = []
    calendar = []
    for name in COSTS:
        left, right = [by[name, method] for method in METHODS]
        for method in METHODS:
            cells = by[name, method]
            require(set(cells) == all_keys, "not all planned cells accounted for")
            grouped.append(clean([name, method, *means(list(cells.values()))]))
            if name == "base":
                for s in symbols:
                    instruments.append(
                        clean([s, method, *means([cells[s, w] for w in range(24)])])
                    )
        compare.append(clean([name, *pair_stats(left, right)]))
        for w in range(24):
            keys = [k for k in paired(left, right) if k[1] == w]
            a, b = [
                fmean(rows[k]["net_pct"] for k in keys) if keys else ""
                for rows in (left, right)
            ]
            calendar.append(
                clean(
                    [
                        name,
                        w,
                        left[symbols[0], w]["start"],
                        len(keys),
                        a,
                        b,
                        b - a if keys else "",
                    ]
                )
            )
    cols = " method planned valid no_train unclosed other_failure no_fills fills rejects exit_rejects mean_gross mean_fees mean_slip mean_funding mean_turnover mean_net_pct mean_dd_pct worst_dd_pct"
    table(folder / "averages.csv", "scenario" + cols, grouped)
    table(folder / "instruments.csv", "symbol" + cols, instruments)
    table(
        folder / "calendar.csv",
        "scenario window start paired sign_pct median_pct diff_pp",
        calendar,
    )
    table(
        folder / "paired.csv",
        "scenario paired active positive_periods sign_pct median_pct diff_pp p025_pp p975_pp active_diff_pp omit_one_min_pp omit_one_max_pp dd_diff_pp turnover_diff",
        compare,
    )
