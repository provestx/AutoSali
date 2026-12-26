"""Visibility, eligibility and missing intervals, strictly upstream of evaluation."""

from collections import Counter, defaultdict
from itertools import groupby

from cohort import MINUTE, derive, rows
from core import (
    CDN,
    NEW,
    PARTS,
    REF,
    H,
    emit,
    read_json,
    records,
    require,
    sha,
    utc,
)
from market import (
    bar,
    funding,
    price_series,
    rates_file,
    raw_folder,
    read_rates,
    symbols,
)


def gaps(stamps):
    for _, group in groupby(
        enumerate(sorted(stamps)), lambda item: item[1] - item[0] * H
    ):
        items = list(group)
        yield items[0][1], items[-1][1] + H, len(items)


def confirm_presence(inputs, dest):
    """Check minutes only where the hourly REST sources missed at least one bar."""
    folder = inputs / "presence"
    sources = read_json(folder / "sources.json")
    request = {f"{s}-candlesticks-{m}.zip" for s, m in sources["requested"]}
    require(
        sources["files"].keys() <= request, "minute archives outside requested names"
    )
    coverage = defaultdict(set)
    anomalies = []
    for name, meta in sorted(sources["files"].items()):
        raw = (folder / name).read_bytes()
        require(
            sha(raw) == meta["sha256"]
            and len(raw) == meta["bytes"]
            and meta["url"].startswith(CDN)
            and meta["url"].split("?")[0].endswith("/" + name),
            name,
        )
        seen = {}
        duplicate_hours = set()
        hours = Counter()
        for sym, o, h, l, c, v, b, q, stamp, flag in rows(raw, name, MINUTE):
            t = int(stamp)
            require(
                not t % 60000
                and name == sym + "-candlesticks-" + utc(t + 8 * H)[:7] + ".zip",
                name,
            )
            p = next((p for p in NEW if PARTS[p].start <= t < PARTS[p].stop), None)
            if p is not None:
                fields = (o, h, l, c, v, b, q, flag)
                if t in seen:
                    duplicate_hours.add(t - t % H)
                    reason = (
                        "duplicate_equal" if seen[t] == fields else "duplicate_conflict"
                    )
                    anomalies.append((name, p, sym, utc(t), reason, *fields))
                    continue
                seen[t] = fields
                try:
                    bar([stamp, o, h, l, c, v, b, q, flag], "trade")
                except (ValueError, OverflowError) as error:
                    reason = error.args[0]
                    code = reason[0] if isinstance(reason, tuple) else "not_numeric"
                    anomalies.append(
                        (name, p, sym, utc(t), code, o, h, l, c, v, b, q, flag)
                    )
                    continue
                hours[(p, sym, t - t % H)] += 1
        for (p, s, t), n in hours.items():
            if n == 60 and t not in duplicate_hours:
                coverage[p, s].add(t)
    emit(
        dest / "minute_failures.csv.gz",
        "source part symbol utc reason open high low close vol base quote confirmed",
        anomalies,
    )
    return coverage


def old_presence():
    # R02 supplemental monthly aggregation counts only. No price substitution.
    coverage = defaultdict(set)
    for r in records(REF / "inputs/crosscheck/hourly.csv.gz"):
        if r["source"] != "monthly" or int(r["minutes"]) != 60:
            continue
        t = int(r["t"])
        p = next(
            (k for k, v in PARTS.items() if v.frozen and v.start <= t < v.stop), None
        )
        require(
            p is not None and t not in coverage[p, r["symbol"]],
            "overlapping monthly evidence",
        )
        coverage[p, r["symbol"]].add(t)
    return coverage


def audit(inputs, dest):
    coverage, missing, fees = [], [], []
    presence = {**confirm_presence(inputs, dest), **old_presence()}
    for part, p in PARTS.items():
        roster = symbols(inputs, part)
        f = rates_file(dest, part)
        invalid = defaultdict(Counter)
        for r in records(f):
            invalid[r["symbol"]][r["status"]] += 1
        rates = read_rates(f, part, roster)
        grid = set(range(p.start, p.stop, H))
        scored = set(range(p.first, p.stop, H))
        for rank, s in enumerate(roster, 1):
            folder = raw_folder(inputs, part)
            prices, price_state, n, extra = price_series(folder, part, s, "trade")
            marks, mark_state, m, mextra = price_series(folder, part, s, "mark")
            failed = {t for t, v in rates[s].items() if v is None}
            good = (prices.keys() & marks.keys()) - failed
            hit = presence.get((part, s), set())
            for kind, reason, empty in (
                ("trade", price_state, grid - prices.keys()),
                ("mark", mark_state, grid - marks.keys()),
                ("funding", "unverified", failed),
            ):
                for a, b, width in gaps(empty):
                    missing.append(
                        (
                            part,
                            s,
                            kind,
                            reason if reason != "ok" else "missing_bar",
                            utc(a),
                            utc(b),
                            width,
                        )
                    )
            coverage.append(
                (
                    part,
                    s,
                    rank,
                    p.hours,
                    len(prices),
                    len(marks),
                    len(good),
                    p.hours - len(good),
                    len(scored),
                    len(scored & good),
                    price_state,
                    mark_state,
                    n,
                    m,
                    extra,
                    mextra,
                    sum(b.base == 0 for b in prices.values()),
                    len(failed),
                    sum(v is not None for v in rates[s].values()),
                    len(hit)
                    if (part, s) in presence or len(prices) != p.hours
                    else None,
                    len(hit - prices.keys()),
                )
            )
            fees.append(
                (
                    part,
                    s,
                    *(
                        invalid[s][k]
                        for k in (
                            "ok",
                            "no_anchor",
                            "no_daily",
                            "no_monthly",
                            "invalid",
                            "conflict",
                        )
                    ),
                )
            )
    emit(
        dest / "coverage.csv",
        "part symbol rank hours trade mark joint missing scored_hours scored_joint trade_api mark_api trade_pages mark_pages outside_trade outside_mark zero_volume unverified_funding matched_funding minute_archive_hours minute_without_hourly",
        coverage,
    )
    emit(dest / "gaps.csv", "part symbol source reason start stop slots", missing)
    emit(
        dest / "funding.csv",
        "part symbol ok no_anchor no_daily no_monthly invalid conflict",
        fees,
    )


def prepare(inputs, dest):
    derive(inputs / "cohort", dest / "cohort")
    for f in (dest / "cohort").glob("*.csv"):
        require(
            f.read_bytes() == (inputs / "cohort" / f.name).read_bytes(),
            ("pre-sample ranks", f),
        )
    funding(inputs, dest)
    audit(inputs, dest)
