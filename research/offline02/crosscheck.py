"""Supplementary data audit. Never feeds model fitting or paper fills."""

import argparse
import concurrent.futures
import csv
import gzip
import math
from collections import Counter, defaultdict
from pathlib import Path

from audit import candle, prices
from collect import META, catalog, get, rows
from common import DAY, INPUTS, PARTS, ROOT, START, H, cohort, js, require, table, utc

CHECKS = ["2025-01-02", "2025-12-26", "2026-04-27", "2026-08-23"]
COLUMNS = "instrument_name open high low close vol vol_ccy vol_quote open_time confirm"


def discover(symbols):
    files = {}
    catalogs = []
    for d in CHECKS:
        u, f = catalog(2, d, d)
        catalogs.append(u)
        files.update(f)
    for d, e in [("2025-01-01", "2025-10-01"), ("2025-11-01", "2026-08-01")]:
        for i in range(0, len(symbols), 5):
            u, f = catalog(
                2, d, e, ",".join(s.removesuffix("-SWAP") for s in symbols[i : i + 5])
            )
            catalogs.append(u)
            files.update(f)
    return files, catalogs


def aggregate(name, raw, universe, issues):
    daily = name.startswith("allswap-")
    label = name.split("-candlesticks-")[1][:-4]
    grouped = defaultdict(dict)
    for sym, o, h, l, c, v, b, q, ts, confirm in rows(raw, name, COLUMNS):
        if sym not in universe:
            continue
        t = int(ts)
        if not START <= t < START + 600 * DAY:
            continue
        require(t % 60000 == 0 and utc(t + 8 * H).startswith(label), (name, sym, t))
        require(daily or name.startswith(sym + "-"), name)
        hour = t - t % H
        block = grouped[sym, hour]
        require(t not in block, (name, sym, t))
        try:
            block[t] = candle([ts, o, h, l, c, v, b, q, confirm], "trade")
        except (ValueError, OverflowError) as exc:
            issues.append((name, sym, utc(t), str(exc)))
            block[t] = None
    for (s, t), x in sorted(grouped.items()):
        x = {t: b for t, b in x.items() if b is not None}
        if len(x) != 60:
            yield s, t, len(x), *[""] * 13
            continue
        bars = [x[r] for r in sorted(x)]
        nonempty = [b for b in bars if b.base]
        first = next((i for i, b in enumerate(bars) if b.base), -1)
        active = (
            (
                nonempty[0].open,
                max(b.high for b in nonempty),
                min(b.low for b in nonempty),
                nonempty[-1].close,
            )
            if nonempty
            else ("", "", "", "")
        )
        yield (
            s,
            t,
            60,
            bars[0].open,
            max(b.high for b in bars),
            min(b.low for b in bars),
            bars[-1].close,
            *[math.fsum(r[i] for r in bars) for i in range(4, 7)],
            bars[0].base,
            first,
            *active,
        )


def batch(args):
    name, url, universe = args
    issues = []
    data = get(url)
    result = list(aggregate(name, data, universe, issues))
    return name, result, issues, META[url]


def fetch(root, dest):
    files, catalogs = discover(cohort(root))
    universe = set(cohort(root))
    records = []
    quarantine = []
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        for i, _ in enumerate(pool.map(get, [files[n] for n in sorted(files)])):
            if i % 50 == 0:
                print("cached", i, flush=True)
    jobs = [(n, files[n], universe) for n in sorted(files)]
    with concurrent.futures.ProcessPoolExecutor(3) as pool:
        for i, (n, result, bad, meta) in enumerate(pool.map(batch, jobs)):
            if i % 20 == 0 or bad:
                print(i, n, len(result), len(bad), flush=True)
            META[files[n]] = meta
            quarantine.extend(bad)
            records.extend(
                ("daily" if n.startswith("allswap-") else "monthly", *row)
                for row in result
            )
    table(dest / "bad_minutes.csv", "file symbol utc reason", quarantine)
    js(
        dest / "sources.json",
        {
            "catalogs": [META[x] for x in catalogs],
            "files": {n: META[u] for n, u in files.items()},
        },
    )
    table(
        dest / "hourly.csv.gz",
        "source symbol t minutes open high low close contracts base quote first_base first_min active_o active_h active_l active_c",
        records,
    )


def differences(ref, values):
    return [
        col
        for col, a, b in zip(ref._fields, ref, values)
        if b == "" or not math.isclose(a, float(b), rel_tol=1e-9, abs_tol=1e-8)
    ]


def check(root, source, out):
    groups = defaultdict(list)
    with gzip.open(source / "hourly.csv.gz", "rt") as f:
        reader = csv.reader(f)
        next(reader)
        for origin, sym, *r in reader:
            groups[origin, sym].append(r)
    summary = []
    issues = []
    ratios = []
    for sym in sorted(cohort(root)):
        series = {}
        for p in PARTS:
            series.update(prices(root, sym, "trade", p)[0])
        if series:
            multipliers = Counter(
                round(b.base / b.contracts, 10) for b in series.values() if b.contracts
            )
            mode = multipliers.most_common(1)[0][0]
            for t, b in sorted(series.items()):
                if b.contracts and not math.isclose(
                    b.base / b.contracts, mode, rel_tol=1e-9
                ):
                    ratios.append((sym, utc(t), mode, b.base / b.contracts))
        daily = {int(r[0]): r[1:] for r in groups["daily", sym]}
        for origin in ("daily", "monthly"):
            data = groups.pop((origin, sym))
            stats = Counter()
            seen = set()
            for stamp, n, *v in data:
                t = int(stamp)
                require(
                    t not in seen and t % H == 0 and START <= t < START + 600 * DAY,
                    (sym, t),
                )
                seen.add(t)
                if origin == "monthly" and t in daily:
                    stats["overlap"] += 1
                    if daily[t] != [n, *v]:
                        stats["overlap_diff"] += 1
                        issues.append(
                            (sym, origin, utc(t), "daily_monthly_disagreement", "")
                        )
                if int(n) != 60:
                    stats["partial"] += 1
                    issues.append((sym, origin, utc(t), "partial", n))
                    continue
                if not float(v[7]):
                    stats["zero_first"] += 1
                if t not in series:
                    stats["only_archive"] += 1
                    continue
                ref = series[t]
                diff = differences(ref, v[:7])
                active_diff = differences(ref, v[9:13] + v[4:7])
                if diff:
                    stats["raw_diff"] += 1
                    if not active_diff:
                        stats["resolved"] += 1
                if active_diff:
                    stats["active_diff"] += 1
                    issues.append(
                        (sym, origin, utc(t), "active_mismatch", ",".join(active_diff))
                    )
                if int(v[8]) > 0:
                    stats["delayed_first"] += 1
            summary.append(
                (
                    sym,
                    origin,
                    len(seen),
                    stats["partial"],
                    stats["only_archive"],
                    len(seen) - stats["partial"] - stats["only_archive"],
                    stats["raw_diff"],
                    stats["resolved"],
                    stats["active_diff"],
                    stats["zero_first"],
                    stats["delayed_first"],
                    stats["overlap"],
                    stats["overlap_diff"],
                    utc(min(seen)),
                    utc(max(seen)),
                )
            )
    require(not groups, "unexpected minute contract")
    table(
        out / "crosscheck.csv",
        "symbol origin hours incomplete only_archive compared raw_diff resolved active_diff zero_first delayed_first overlap overlap_diff first last",
        summary,
    )
    table(out / "crosscheck_issues.csv", "symbol origin utc reason detail", issues)
    table(out / "unit_outliers.csv", "symbol utc mode observed", ratios)


def liquidity(source, folder):
    """Ex-post only. Future minute turnover is never used to choose or price a fill."""
    wanted = defaultdict(list)
    with gzip.open(folder / "ledger.csv.gz", "rt") as f:
        for r in csv.DictReader(f):
            if float(r["delta"]):
                key = r["symbol"], r["method"], r["lag"]
                wanted[r["symbol"], int(r["t"])].append(
                    (key, abs(float(r["delta"])), r["open"])
                )
    counts = defaultdict(Counter)
    with gzip.open(source / "hourly.csv.gz", "rt") as f:
        for r in csv.DictReader(f):
            if r["source"] != "monthly":
                continue
            for key, qty, price in wanted.pop((r["symbol"], int(r["t"])), []):
                c = counts[key]
                c["fills"] += 1
                if int(r["minutes"]) != 60:
                    c["missing"] += 1
                    continue
                base = float(r["first_base"])
                c["no_trades"] += int(not base)
                c["over_all"] += int(qty > base)
                c["above_one_pct"] += int(qty > base * 0.01)
                c["price_conflict"] += int(
                    not r["active_o"] or float(price) != float(r["active_o"])
                )
    for missing in wanted.values():
        for key, qty, price in missing:
            counts[key]["fills"] += 1
            counts[key]["missing"] += 1
    cols = "fills missing no_trades over_all above_one_pct price_conflict"
    table(
        folder / "liquidity.csv",
        "symbol method lag " + cols,
        ((*key, *[v[c] for c in cols.split()]) for key, v in sorted(counts.items())),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--download", action="store_true")
    p.add_argument("--dest", type=Path, default=ROOT / "local" / "crosscheck")
    args = p.parse_args()
    require(
        args.dest.resolve().is_relative_to(ROOT / "local"),
        "use local/ for scratch output",
    )
    if args.download:
        fetch(INPUTS, args.dest)
    else:
        check(INPUTS, INPUTS / "crosscheck", args.dest)
