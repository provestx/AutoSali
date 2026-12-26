"""Local archive validation, day/month funding reconciliation and bar checks."""

import csv
import gzip
import itertools
import json
import math
import zipfile
from collections import Counter, defaultdict
from decimal import Decimal
from typing import NamedTuple

from collect import dates, page_url, rank, rank_day, rows
from common import (
    CDN,
    DAY,
    MARKETS,
    PARTS,
    RANK_DAYS,
    START,
    H,
    bounds,
    cohort,
    require,
    sha,
    table,
    utc,
)


def verified(raw, meta):
    require(len(raw) == meta["bytes"] and sha(raw) == meta["sha256"], meta["url"])
    return raw


def verify_ranking(root, deep=False):
    folder = root / "cohort"
    days = defaultdict(dict)
    with (folder / "daily.csv").open() as f:
        for r in csv.DictReader(f):
            day, sym = r["day"], r["symbol"]
            require(sym not in days[day], "duplicate daily total")
            days[day][sym] = (
                int(r["minutes"]),
                int(r["errors"]),
                Decimal(r["quote_usdt"]),
            )
    if deep:
        meta = json.loads((folder / "sources.json").read_text())
        require(len(meta) == 8, "cohort sources")
        for item, d in zip(meta[1:], RANK_DAYS):
            name = f"allswap-candlesticks-{d}.zip"
            raw = verified((folder / name).read_bytes(), item)
            require(
                rank_day(d, item["url"], raw) == days[d], f"daily totals differ {d}"
            )
    with (folder / "ranking.csv").open() as f:
        actual = list(csv.reader(f))[1:]
    require(actual == [list(map(str, r)) for r in rank(days)], "cohort reranking")
    return cohort(root)


def archive(root, mode, instruments):
    folder = root / "archives"
    files = json.loads((folder / f"{mode}.json").read_text())["files"]
    selected = defaultdict(dict)
    presence = defaultdict(set)
    quarantine = []
    daily = mode == "daily"
    if daily:
        require(
            set(files) == {f"allswap-fundingrates-{d}.zip" for d in dates()},
            "daily files",
        )
    else:
        expected = {
            f"{s}-fundingrates-{d[:7]}.zip" for s in instruments for d in dates()
        }
        require(set(files) <= expected, "unexpected monthly files")
    with zipfile.ZipFile(folder / f"{mode}.zip") as z:
        require(z.namelist() == sorted(files), mode)
        for name, meta in files.items():
            require(
                meta["url"].startswith(CDN + "swaprates/" + mode + "/")
                and meta["url"].split("?")[0].endswith("/" + name),
                name,
            )
            raw = verified(z.read(name), meta)
            label = name.split("-fundingrates-")[1][:-4]
            seen = set()
            for sym, rate, ts in rows(
                raw, name, "instrument_name funding_rate funding_time"
            ):
                t = int(ts)
                require(utc(t + 8 * H).startswith(label), (name, sym, t))
                require((sym, t) not in seen, (name, sym, t))
                seen.add((sym, t))
                if not daily:
                    require(name.startswith(sym + "-fundingrates-"), name)
                if not START <= t < START + 600 * DAY:
                    continue
                if rate == "None" or t % H:
                    quarantine.append(
                        (mode, name, sym, utc(t), rate, int(sym in instruments))
                    )
                    if sym in instruments:
                        selected[sym][t - t % H] = "invalid"
                    continue
                require(Decimal(rate).is_finite(), (name, sym, t))
                if daily and sym.endswith("-USDT-SWAP"):
                    presence[sym].add((t - START) // DAY)
                if sym in instruments:
                    require(t not in selected[sym], (sym, t))
                    selected[sym][t] = rate
    return selected, presence, quarantine


def funding_rows(daily, monthly, start, stop):
    # Never infer an omitted 8-hourly anchor from an absence in both sources.
    times = set(range(start, stop, 8 * H)) | set(daily) | set(monthly)
    for t in sorted(times):
        if not start <= t < stop:
            continue
        d, m = daily.get(t, ""), monthly.get(t, "")
        if "invalid" in (d, m):
            status = "invalid"
        elif d and m:
            status = "ok" if Decimal(d) == Decimal(m) else "conflict"
        else:
            status = ("no_monthly" if d else "no_daily") if d or m else "no_anchor"
        yield t, d, m, status


def reconcile(root, dest):
    instruments = verify_ranking(root)
    daily, presence, bad_daily = archive(root, "daily", set(instruments))
    monthly, _, bad_month = archive(root, "monthly", set(instruments))
    table(
        dest / "quarantine.csv",
        "source file symbol utc rate selected",
        bad_daily + bad_month,
    )
    table(
        dest / "observed.csv",
        "symbol selected first_utc last_utc days_seen internal_days_absent",
        (
            (
                s,
                int(s in instruments),
                utc(START + min(ds) * DAY)[:10],
                utc(START + max(ds) * DAY)[:10],
                len(ds),
                max(ds) - min(ds) + 1 - len(ds),
            )
            for s, ds in sorted(presence.items())
        ),
    )
    summaries = []
    for part in PARTS:
        start, stop = bounds(part)
        events = []
        for sym in instruments:
            block = list(funding_rows(daily[sym], monthly[sym], start, stop))
            stats = Counter(r[-1] for r in block)
            ok = [r[0] for r in block if r[-1] == "ok"]
            intervals = Counter((b - a) // H for a, b in itertools.pairwise(ok))
            summaries.append(
                [
                    part,
                    sym,
                    stats["ok"],
                    stats["no_daily"],
                    stats["no_monthly"],
                    stats["no_anchor"],
                    stats["conflict"],
                    stats["invalid"],
                    *[intervals[h] for h in (1, 2, 4, 8)],
                    sum(n for h, n in intervals.items() if h not in (1, 2, 4, 8)),
                ]
            )
            events.extend((sym, *r) for r in block)
        table(dest / part / "funding.csv.gz", "symbol t daily monthly status", events)
    table(
        dest / "funding_summary.csv",
        "part symbol matched no_daily no_monthly no_anchor conflict invalid gap1h gap2h gap4h gap8h other_gap",
        summaries,
    )


def read_funding(path, part, symbols):
    result = {s: {} for s in symbols}
    start, stop = bounds(part)
    with gzip.open(path, "rt") as f:
        for sym, t, d, m, status in list(csv.reader(f))[1:]:
            t = int(t)
            require(t % H == 0 and start <= t < stop and t not in result[sym], (sym, t))
            if status == "ok":
                require(math.isfinite(float(d)) and Decimal(d) == Decimal(m), (sym, t))
                result[sym][t] = float(d)
            else:
                require(
                    status
                    in ("no_monthly", "no_daily", "no_anchor", "conflict", "invalid"),
                    status,
                )
                result[sym][t] = None
    for rates in result.values():
        for t in range(start, stop, 8 * H):
            rates.setdefault(t, None)
    return result


class Bar(NamedTuple):
    open: float
    high: float
    low: float
    close: float
    contracts: float = 0.0
    base: float = 0.0
    quote: float = 0.0


def candle(row, kind):
    require(
        len(row) == (9 if kind == "trade" else 6) and row[-1] == "1",
        ("unconfirmed/shape", row),
    )
    b = Bar(*map(float, row[1:-1]))
    require(all(math.isfinite(x) for x in b), ("nonfinite", row))
    require(
        0 < b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high,
        ("OHLC", row),
    )
    if kind == "trade":
        require(
            min(b[4:]) >= 0 and (b.base == 0) == (b.contracts == 0) == (b.quote == 0),
            ("volume", row),
        )
        if b.base:
            require(
                b.low * (1 - 1e-5) <= b.quote / b.base <= b.high * (1 + 1e-5),
                ("VWAP", row),
            )
    return b


def prices(root, sym, kind, part):
    start, stop = bounds(part)
    path = root / part / (sym + "." + kind + ".jsonl.gz")
    bars, pages, outside, status = {}, 0, 0, "ok"
    cursor = stop
    with gzip.open(path, "rt") as f:
        for line in f:
            pages += 1
            meta = json.loads(line)
            limit = min(300, (cursor - start) // H)
            require(
                status == "ok"
                and limit > 0
                and meta["url"] == page_url(kind, sym, cursor, limit),
                ("wrong page", path, pages),
            )
            payload = json.loads(verified(meta["body"].encode(), meta))
            require(
                payload["code"] in ("0", "51001") and len(payload["data"]) <= limit,
                path,
            )
            if payload["code"] == "51001" or not payload["data"]:
                status = "unknown_id" if payload["code"] == "51001" else "empty_page"
                continue
            for row in payload["data"]:
                t = int(row[0])
                require(t % H == 0 and t < cursor, ("time/duplicate", sym, t, cursor))
                cursor = t
                b = candle(row, kind)
                if t >= start:
                    bars[t] = b
                else:
                    outside += 1
    require(
        pages and (cursor <= start or status != "ok"),
        ("truncated file", sym, part, kind),
    )
    return bars, (pages, status, outside)


def ranges(missing):
    left = last = None
    for t in sorted(missing):
        if left is not None and t != last + H:
            yield left, last + H
            left = None
        if left is None:
            left = t
        last = t
    if left is not None:
        yield left, last + H


def coverage(root, dest):
    symbols = verify_ranking(root)
    entries, gaps = [], []
    for part in PARTS:
        a, b = bounds(part)
        grid = set(range(a, b, H))
        rates = read_funding(dest / part / "funding.csv.gz", part, symbols)
        for s in symbols:
            pair = set(grid)
            for k in MARKETS:
                series, (pages, status, extra) = prices(root, s, k, part)
                pair.intersection_update(series)
                entries.append(
                    (
                        part,
                        s,
                        k,
                        status,
                        pages,
                        len(grid),
                        len(series),
                        len(grid) - len(series),
                        extra,
                        sum(not x.base for x in series.values())
                        if k == "trade"
                        else "",
                    )
                )
                for left, right in ranges(grid - set(series)):
                    gaps.append(
                        (part, s, k, status, utc(left), utc(right), (right - left) // H)
                    )
            invalid = {t for t, v in rates[s].items() if v is None}
            for left, right in ranges(invalid):
                gaps.append(
                    (
                        part,
                        s,
                        "funding",
                        "unverified",
                        utc(left),
                        utc(right),
                        (right - left) // H,
                    )
                )
            n = len(pair - invalid)
            entries.append(
                (
                    part,
                    s,
                    "joint",
                    "full" if n == len(grid) else "incomplete",
                    "",
                    len(grid),
                    n,
                    len(grid) - n,
                    "",
                    "",
                )
            )
    table(
        dest / "coverage.csv",
        "part symbol kind status pages expected observed missing outside zero_volume",
        entries,
    )
    table(
        dest / "gaps.csv",
        "part symbol source reason from_utc to_exclusive_utc slots",
        gaps,
    )
