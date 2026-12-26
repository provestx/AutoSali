"""Offline price checks and funding reconciliation. Source responses are never edited."""

import gzip
import json
import math
import zipfile
from collections import defaultdict
from decimal import Decimal
from typing import NamedTuple

from cohort import rows
from core import (
    CDN,
    NEW,
    PARTS,
    REF,
    H,
    dates_for,
    emit,
    names,
    read_json,
    records,
    require,
    sha,
    url_price,
    utc,
)


class Bar(NamedTuple):
    open: float
    high: float
    low: float
    close: float
    contracts: float = 0.0
    base: float = 0.0
    quote: float = 0.0


def bar(row, kind):
    require(
        kind in ("trade", "mark")
        and len(row) == (9 if kind == "trade" else 6)
        and row[-1] == "1",
        ("confirmation or fields", row),
    )
    b = Bar(*map(float, row[1:-1]))
    require(
        all(math.isfinite(n) for n in b)
        and 0 < b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high,
        ("bad price", row),
    )
    require(
        min(b[4:]) >= 0 and bool(b.contracts) == bool(b.base) == bool(b.quote),
        ("bad volume", row),
    )
    if b.base:
        require(
            b.low * (1 - 1e-5) <= b.quote / b.base <= b.high * (1 + 1e-5),
            ("invalid vwap", row),
        )
    return b


def price_series(folder, part, sym, kind):
    period = PARTS[part]
    cursor = period.stop
    out = {}
    state = "ok"
    pages = before = 0
    with gzip.open(folder / f"{sym}.{kind}.jsonl.gz", "rt") as f:
        for record in f:
            pages += 1
            meta = json.loads(record)
            limit = min(300, (cursor - period.start) // H)
            require(
                state == "ok" and meta["url"] == url_price(kind, sym, cursor, limit),
                ("page bounds", part, sym, kind, pages),
            )
            body = meta["body"].encode()
            require(
                len(body) == meta["bytes"] and sha(body) == meta["sha256"],
                "response digest",
            )
            answer = json.loads(body)
            require(
                answer["code"] in ("0", "51001") and len(answer["data"]) <= limit,
                ("response", sym),
            )
            if answer["code"] == "51001":
                require(not answer["data"], "unknown code with data")
                state = "unknown_id"
            elif not answer["data"]:
                state = "empty_page"
            for row in answer["data"]:
                t = int(row[0])
                require(
                    not t % H and t < cursor, ("bar clock, duplicate or order", sym, t)
                )
                cursor = t
                if t >= period.start:
                    out[t] = bar(row, kind)
                else:
                    before += 1
    require(
        pages > 0 and (cursor <= period.start or state != "ok"),
        ("truncated", sym, part, kind),
    )
    return out, state, pages, before


def symbols(inputs, part):
    return names(
        (REF / "inputs" if PARTS[part].training == "fit02" else inputs)
        / "cohort/ranking.csv"
    )


def raw_folder(inputs, part):
    return REF / "inputs" / PARTS[part].frozen if PARTS[part].frozen else inputs / part


def archive(inputs, mode):
    daily = mode == "daily"
    folder = inputs / "funding"
    files = read_json(folder / (mode + ".json"))["files"]
    cohorts = {p: set(symbols(inputs, p)) for p in NEW}
    if daily:
        require(
            set(files) == {f"allswap-fundingrates-{d}.zip" for d in dates_for(NEW)},
            "daily funding set",
        )
    else:
        expected = {
            f"{s}-fundingrates-{d[:7]}.zip"
            for p in NEW
            for s in cohorts[p]
            for d in dates_for([p])
        }
        require(set(files) <= expected, "monthly funding set")
    points = defaultdict(dict)
    with zipfile.ZipFile(folder / (mode + ".zip")) as container:
        require(container.namelist() == sorted(files), "funding members")
        for name, meta in files.items():
            raw = container.read(name)
            require(
                meta["url"].startswith(CDN + "swaprates/" + mode + "/")
                and meta["url"].split("?")[0].endswith("/" + name)
                and sha(raw) == meta["sha256"]
                and len(raw) == meta["bytes"],
                name,
            )
            label = name.split("-fundingrates-")[1][:-4]
            seen = set()
            for sym, value, stamp in rows(
                raw, name, "instrument_name funding_rate funding_time"
            ):
                t = int(stamp)
                require(
                    utc(t + 8 * H).startswith(label)
                    and (daily or name.startswith(sym + "-fundingrates-")),
                    (name, sym, stamp),
                )
                require((sym, t) not in seen, ("duplicate rate", sym, t))
                seen.add((sym, t))
                key = next(
                    (p for p in NEW if PARTS[p].start <= t < PARTS[p].stop), None
                )
                if key is None or sym not in cohorts[key]:
                    continue
                group = points[key, sym]
                hour = t - t % H
                if value == "None" or t % H:
                    group[hour] = "invalid"
                elif group.get(hour) != "invalid":
                    require(
                        Decimal(value).is_finite() and hour not in group,
                        ("rate or duplicate", sym, t),
                    )
                    group[hour] = value
    return points


def compare(d, m):
    if "invalid" in (d, m):
        return "invalid"
    if d and m:
        return (
            "ok" if Decimal(d) == Decimal(m) and Decimal(d).is_finite() else "conflict"
        )
    if d or m:
        return "no_monthly" if d else "no_daily"
    return "no_anchor"


def funding(inputs, dest):
    day, month = (archive(inputs, m) for m in ("daily", "monthly"))
    for part in NEW:
        p = PARTS[part]
        events = []
        for sym in symbols(inputs, part):
            d, m = day[part, sym], month[part, sym]
            times = (
                set(range((p.start + 8 * H - 1) // (8 * H) * 8 * H, p.stop, 8 * H))
                | set(d)
                | set(m)
            )
            for t in sorted(times):
                x, y = d.get(t, ""), m.get(t, "")
                events.append((sym, t, x, y, compare(x, y)))
        emit(dest / part / "rates.csv.gz", "symbol t daily monthly status", events)


def rates_file(prepared, part):
    return (
        REF / "audit" / PARTS[part].frozen / "funding.csv.gz"
        if PARTS[part].frozen
        else prepared / part / "rates.csv.gz"
    )


def read_rates(path, part, universe):
    rates = {s: {} for s in universe}
    p = PARTS[part]
    for row in records(path):
        s, t, d, m, state = (
            row[k] for k in ("symbol", "t", "daily", "monthly", "status")
        )
        t = int(t)
        require(
            s in rates and p.start <= t < p.stop and t % H == 0 and t not in rates[s],
            ("funding clock", s, t),
        )
        require(
            compare(d, m) == state and (state != "ok" or math.isfinite(float(d))),
            ("funding match", s, t),
        )
        rates[s][t] = float(d) if state == "ok" else None
    for series in rates.values():
        for t in range(p.start, p.stop, H):
            if t % (8 * H) == 0:
                series.setdefault(t, None)
    return rates
