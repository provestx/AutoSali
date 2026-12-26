"""Predefined denominators for independent windows and carried accounts. All figures are simulated."""

import math
from collections import Counter, defaultdict
from statistics import median

from core import PARTS, SIDES, emit, json_file, records, require, utc

CATEGORIES = ("training", "missing", "blocked", "idle", "active")


def classification(a, b):
    status = [x["status"] for x in (a, b)]
    if "insufficient_train" in status:
        require(status == ["insufficient_train"] * 2, "one-sided exclusion")
        return "training", "insufficient_train"
    if not set(status) <= {"ok", "unclosed"}:
        return "missing", next(s for s in status if s not in ("ok", "unclosed"))
    if "unclosed" in status:
        return "blocked", (
            "both" if status == ["unclosed"] * 2 else SIDES[status.index("unclosed")]
        )
    fills = [int(x["fills"]) > 0 for x in (a, b)]
    if any(fills):
        return "active", "both" if all(fills) else SIDES[fills.index(True)]
    causes = [
        code
        for field, code in (
            ("entry_rejects", "capacity"),
            ("lot_rejects", "lot"),
            ("volume_rejects", "volume"),
        )
        if any(int(r[field]) for r in (a, b))
    ]
    return "idle", ("flat" if not causes else "mixed" if len(causes) > 1 else causes[0])


def grouped(rows):
    pairs = defaultdict(dict)
    for row in rows:
        key = (row["mode"], row["symbol"], int(row["window"]))
        require(
            row["method"] in SIDES and row["method"] not in pairs[key],
            ("duplicate path", key),
        )
        pairs[key][row["method"]] = row
    for key, group in pairs.items():
        require(set(group) == set(SIDES), ("unmatched path", key))
        a, b = group["sign"], group["median"]
        require(
            a["start"] == b["start"] and a["stop"] == b["stop"], "calendar mismatch"
        )
        yield key, a, b


def gap(a, b, name):
    return (
        round(float(b[name]) - float(a[name]), 10)
        if a[name] != "" and b[name] != ""
        else None
    )


def make_pairs(part, data):
    p = PARTS[part]
    reset, carry = [], []
    for (mode, s, w), a, b in grouped(data):
        category, reason = classification(a, b)
        closed = category in ("active", "idle")
        diff = gap(a, b, "net_bp")
        mark = gap(a, b, "marked_bp")
        require(closed == (diff is not None), "asymmetric settlement")
        target = reset if mode == "reset" else carry
        require(
            (
                mode == "reset"
                and 0 <= w < len(p.windows)
                and a["start"] == utc(p.windows[w])
            )
            or (
                mode == "carry"
                and w == -1
                and not p.frozen
                and a["start"] == utc(p.first)
            ),
            "path calendar",
        )
        require(
            (mark is not None)
            == (not p.frozen and category in ("blocked", "idle", "active")),
            "mark denominator",
        )
        if category == "idle":
            require(not diff, "zero activity with nonzero net")
        item = {
            "part": part,
            "symbol": s,
            "window": w,
            "start": a["start"],
            "stop": a["stop"],
            "category": category,
            "reason": reason,
            "settled_diff_bp": diff,
            "marked_diff_bp": mark,
        }
        for side, d in zip(SIDES, (a, b)):
            for k in (
                "status",
                "fills",
                "entry_rejects",
                "exit_rejects",
                "lot_rejects",
                "volume_rejects",
                "net_bp",
                "marked_bp",
                "residual_usdt",
                "dd_bp",
                "marked_dd_bp",
                "best_entry_capacity_fraction",
                "min_rejected_lot_usdt",
                "consecutive_exit_rejects",
                "last_request",
                "last_capacity",
                "fees",
                "slip",
                "funding",
                "turnover",
                "blocked_boundaries",
                "crossings",
                "retry_hours",
                "funding_on_retry",
                "held_hours",
                "first_failure",
            ):
                item[side + "_" + k] = d["failed_at" if k == "first_failure" else k]
        target.append(item)
    require(
        len(reset) == 30 * len(p.windows) and len(carry) == (0 if p.frozen else 30),
        "planned seats",
    )
    return reset, carry


def avg(values):
    data = list(map(float, values))
    return round(math.fsum(data) / len(data), 9) if data else None


def composition(pairs):
    counts = Counter(r["category"] for r in pairs)
    out = {"planned": len(pairs), **{x: counts[x] for x in CATEGORIES}}
    for cat, rs in (
        ("blocked", ("both", "sign", "median")),
        ("idle", ("capacity", "lot", "volume", "flat", "mixed")),
        ("active", ("both", "sign", "median")),
    ):
        for reason in rs:
            out[cat + "_" + reason] = sum(
                r["category"] == cat and r["reason"] == reason for r in pairs
            )
        require(sum(out[cat + "_" + x] for x in rs) == counts[cat], "lost subcategory")
    require(sum(counts[x] for x in CATEGORIES) == len(pairs), "lost category")
    return out


def sample(pairs, marked=False):
    label = "marked" if marked else "settled"
    field = label + "_diff_bp"
    data = [r for r in pairs if r[field] is not None]
    stats = {"count": len(data), "diff_bp": avg(r[field] for r in data)}
    for m in SIDES:
        for item in (
            ("marked_bp" if marked else "net_bp"),
            ("marked_dd_bp" if marked else "dd_bp"),
            "fees",
            "slip",
            "funding",
            "turnover",
        ):
            stats[m + "_" + item] = avg(r[m + "_" + item] for r in data)
        stats[m + "_ends_open"] = sum(r[m + "_status"] == "unclosed" for r in data)
        stats[m + "_total_abs_residual_usdt"] = round(
            math.fsum(abs(float(r[m + "_residual_usdt"])) for r in data), 8
        )
    return stats


def by_group(rows, label):
    entries = defaultdict(list)
    for r in rows:
        entries[r[label]].append(r)
    for k, group in entries.items():
        yield {
            label: k,
            **composition(group),
            "settled_diff_bp": sample(group)["diff_bp"],
            "marked_diff_bp": sample(group, True)["diff_bp"],
        }


def retry_rows(paths, waits):
    result = {}
    for m in SIDES:
        subset = [r for r in paths if r[m + "_marked_bp"] != ""]
        w = [r for r in waits if r["method"] == m]
        completed = [int(r["hours_observed"]) for r in w if int(r["resolved"])]
        censored = [int(r["hours_observed"]) for r in w if not int(r["resolved"])]
        open_boundaries = sum(int(r[m + "_blocked_boundaries"]) for r in subset)
        crossings = sum(int(r[m + "_crossings"]) for r in subset)
        retry = sum(int(r[m + "_retry_hours"]) for r in subset)
        require(retry == sum(completed + censored), "wait-hour mismatch")
        require(open_boundaries - crossings == len(censored), "carried exposure count")
        result[m] = {
            "blocked_ends": open_boundaries,
            "crossings": crossings,
            "episodes": len(w),
            "cleared": len(completed),
            "unresolved": len(censored),
            "observed_retry_hours": retry,
            "median_resolved_hours": median(completed) if completed else None,
            "max_resolved_hours": max(completed, default=None),
            "max_censored_hours": max(censored, default=None),
            "pending_funding_usdt": round(
                math.fsum(float(x["funding_while_waiting"]) for x in w), 8
            ),
        }
    return result


def classification_stats(rows):
    stats = composition(rows)
    blocked = [r for r in rows if r["category"] == "blocked"]
    active = [r for r in rows if r["category"] == "active"]
    strict = [r for r in active if r["reason"] == "both"]
    stats["active_symbols"] = len({r["symbol"] for r in active})
    stats["settled"] = sample(rows)
    stats["with_activity"] = sample(active)
    stats["both_active"] = sample(strict)
    stats["marked_all"] = sample(rows, True)
    stats["marked_blocked"] = sample(blocked, True)
    time = list(by_group(rows, "window"))
    omitted = [
        sample(r for r in rows if r["window"] != x["window"])["diff_bp"] for x in time
    ]
    valid = [d for d in omitted if d is not None]
    stats["leave_one_period_out"] = {
        "low_bp": min(valid, default=None),
        "high_bp": max(valid, default=None),
        "valid": len(valid),
        "periods": len(time),
    }
    stats["positive_periods"] = sum(
        x["settled_diff_bp"] is not None and x["settled_diff_bp"] > 0 for x in time
    )
    stats["scored_periods"] = sum(x["settled_diff_bp"] is not None for x in time)
    return stats


def dictionaries(path, values):
    data = list(values)
    require(data, ("no output", path))
    emit(path, list(data[0]), (x.values() for x in data))


def measure(part, folder):
    rows, carry = make_pairs(part, records(folder / "paths.csv"))
    dictionaries(folder / "windows.csv", rows)
    dictionaries(folder / "periods.csv", by_group(rows, "window"))
    dictionaries(folder / "instruments.csv", by_group(rows, "symbol"))
    stats = classification_stats(rows)
    if carry:
        dictionaries(folder / "continuous.csv", carry)
        stats["continuous"] = sample(carry, True)
        stats["retries"] = retry_rows(carry, list(records(folder / "waits.csv")))
    json_file(folder / "summary.json", stats)
    return stats
