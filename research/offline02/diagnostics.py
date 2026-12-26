"""After-the-fact diagnostics only. Does not fit models, alter paths or rank candidates."""

import csv
import gzip
import itertools
from collections import Counter, defaultdict
from pathlib import Path
from statistics import fmean

from common import ROOT, require, table, utc
from engine import METHODS
from summary import clean, interval, load, paired


def common_latency(part, data):
    keys = set(paired(data["base", "sign"], data["base", "median"]))
    keys = sorted(
        keys.intersection(paired(data["delay", "sign"], data["delay", "median"]))
    )
    require(keys, "empty latency comparison")

    def gap(k, scenario):
        return (
            data[scenario, "median"][k]["net_pct"]
            - data[scenario, "sign"][k]["net_pct"]
        )

    changes = defaultdict(list)
    for k in keys:
        changes[k[1]].append(gap(k, "delay") - gap(k, "base"))
    return clean(
        [
            part,
            len(keys),
            *(fmean(gap(k, s) for k in keys) for s in ("base", "delay")),
            fmean(gap(k, "delay") - gap(k, "base") for k in keys),
            *interval(changes),
        ]
    )


def matched(part, data):
    a, b = [data["base", m] for m in METHODS]
    keys = paired(a, b)
    active = [k for k in keys if a[k]["fills"] or b[k]["fills"]]
    for m in METHODS:
        values = data["base", m]
        for which, sample in [("all", keys), ("active", active)]:
            require(sample, "empty diagnostic stratum")
            yield clean(
                [
                    part,
                    which,
                    m,
                    len(sample),
                    sum(values[k]["fills"] for k in sample),
                    sum(values[k]["fills"] > 0 for k in sample),
                    *[
                        fmean(values[k][c] for k in sample)
                        for c in (
                            "net_pct",
                            "dd_pct",
                            "gross",
                            "fees",
                            "slip",
                            "funding",
                            "turnover",
                        )
                    ],
                ]
            )


def failures(folder, part, data):
    by = defaultdict(Counter)
    with gzip.open(folder / "ledger.csv.gz", "rt") as f:
        for key, group in itertools.groupby(
            csv.DictReader(f),
            lambda r: (r["symbol"], int(r["window"]), r["method"], r["lag"]),
        ):
            sym, w, method, lag = key
            records = list(group)
            cell = data["base" if lag == "2" else "delay", method][sym, w]
            c = by[method, lag]
            c["n"] += 1
            c.update(x["action"] for x in records)
            c["no_trade"] += int(not cell["fills"])
            c["exit_failure_windows"] += int(cell["exit_rejects"] > 0)
            if cell["status"] == "unclosed":
                final = records[-1]
                require(final["action"] == "reject_exit", "unexpected unresolved cause")
                c["unclosed"] += 1
                c["mark_notional"] += abs(float(final["position"])) * float(
                    final["mark_close"]
                )
                n = len(
                    list(
                        itertools.takewhile(
                            lambda x: x["action"] == "reject_exit", reversed(records)
                        )
                    )
                )
                c["longest_final_run"] = max(c["longest_final_run"], n)
                yield [
                    part,
                    sym,
                    w,
                    method,
                    lag,
                    final["t"],
                    final["position"],
                    final["mark_close"],
                    round(
                        abs(float(final["position"])) * float(final["mark_close"]), 8
                    ),
                    n,
                ]
    for (method, lag), c in sorted(by.items()):
        require(c["open"] - c["close"] == c["unclosed"], "entry/exit conservation")
        c["mean_residual"] = (
            c["mark_notional"] / c["unclosed"] if c["unclosed"] else 0.0
        )
        c["entry_attempts"] = sum(
            c[k] for k in ("open", "reject_entry", "reject_lot", "reject_no_volume")
        )
        c["exit_attempts"] = c["close"] + c["reject_exit"]
        yield (part, method, lag, c)


def volume_checks(dest):
    ledger = defaultdict(list)
    for part in ("validation", "holdout"):
        with gzip.open(ROOT / "results" / part / "ledger.csv.gz", "rt") as f:
            for event in csv.DictReader(f):
                if float(event["delta"]):
                    ledger[event["symbol"], event["t"]].append((part, event))
    flagged = []
    with gzip.open(ROOT / "inputs/crosscheck/hourly.csv.gz", "rt") as f:
        for r in csv.DictReader(f):
            if r["source"] != "monthly":
                continue
            for part, e in ledger.pop((r["symbol"], r["t"]), []):
                n = abs(float(e["delta"]))
                denominator = float(r["first_base"] or 0)
                if n > 0.01 * denominator:
                    flagged.append(
                        (
                            part,
                            e["symbol"],
                            e["window"],
                            e["method"],
                            e["lag"],
                            utc(int(e["t"])),
                            e["action"],
                            e["delta"],
                            e["open"],
                            r["first_base"],
                            int(n > denominator),
                        )
                    )
    require(not ledger, "minute sample unavailable")
    table(
        dest / "minute_flags.csv",
        "part symbol window method lag utc action qty open first_base above_total",
        flagged,
    )


def coverage_sensitivity(part, data):
    """Descriptive missing-outcome tipping point, not an estimated or imputed return."""
    a, b = [data["base", m] for m in METHODS]
    matched_keys = paired(a, b)
    unresolved = sum("unclosed" in (a[k]["status"], b[k]["status"]) for k in a)
    diff = sum(b[k]["net_pct"] - a[k]["net_pct"] for k in matched_keys)
    counts = Counter(k[0] for k in matched_keys if a[k]["fills"] or b[k]["fills"])
    most = sorted(counts, key=lambda s: (-counts[s], s))[:3]
    return clean(
        [
            part,
            len(matched_keys),
            unresolved,
            len(counts),
            sum(counts.values()),
            ",".join(most),
            sum(counts[s] for s in most),
            -diff * 100 / unresolved if unresolved else "",
        ]
    )


def build(dest):
    volume_checks(dest)
    exits = []
    liquid = []
    open_rows = []
    coverage = []
    timing = []
    pairs = []
    reasons = []
    exit_cols = "n no_trade entry_attempts open reject_entry reject_lot reject_no_volume exit_attempts close reject_exit exit_failure_windows unclosed mean_residual longest_final_run"
    liquid_cols = "fills missing no_trades over_all above_one_pct price_conflict"
    for part in ("validation", "holdout"):
        folder = ROOT / "results" / part
        data = load(folder / "windows.csv")
        timing.append(common_latency(part, data))
        coverage.append(coverage_sensitivity(part, data))
        pairs.extend(matched(part, data))
        reason_counts = Counter()
        for key, sign in data["base", "sign"].items():
            median = data["base", "median"][key]
            if sign["status"] == median["status"] == "ok":
                label = (
                    "paired_active"
                    if sign["fills"] or median["fills"]
                    else "paired_flat"
                )
            elif sign["status"] == median["status"] == "insufficient_train":
                label = "no_train"
            else:
                label = "sign_" + sign["status"] + "_median_" + median["status"]
            reason_counts[label] += 1
        reasons.extend((part, k, v) for k, v in sorted(reason_counts.items()))
        for row in failures(folder, part, data):
            if isinstance(row, list):
                open_rows.append(row)
            else:
                p, m, lag, c = row
                exits.append(clean([p, m, lag, *[c[k] for k in exit_cols.split()]]))
        counts = defaultdict(Counter)
        with (folder / "liquidity.csv").open() as f:
            for r in csv.DictReader(f):
                counts[r["method"], r["lag"]].update(
                    {k: int(r[k]) for k in liquid_cols.split()}
                )
        for (m, lag), c in sorted(counts.items()):
            liquid.append((part, m, lag, *[c[k] for k in liquid_cols.split()]))
    table(
        dest / "censoring.csv",
        "part comparable unresolved active_instruments active_windows top_three top_three_windows hypothetical_offset_bp",
        coverage,
    )
    table(dest / "comparison_set.csv", "part status windows", reasons)
    table(
        dest / "timing.csv",
        "part paired base_gap_pp delayed_gap_pp change_pp change_p025_pp change_p975_pp",
        timing,
    )
    table(
        dest / "components.csv",
        "part subset method n fills with_trades net_pct dd_pct gross fees slip funding turnover",
        pairs,
    )
    table(
        dest / "unclosed.csv",
        "part symbol window method lag t units mark_close abs_exposure_usdt final_exit_reject_run",
        open_rows,
    )
    table(dest / "exits.csv", "part method lag " + exit_cols, exits)
    table(dest / "liquidity.csv", "part method lag " + liquid_cols, liquid)


if __name__ == "__main__":
    import sys
    import tempfile

    import run

    sys.addaudithook(run.offline)
    (ROOT / "local").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "local") as tmp:
        build(Path(tmp))
        run.compare(ROOT / "diagnostics", Path(tmp))
    print("PASS: supplemental diagnostics reproduced")
