"""Rebuild the pre-sample ranks from the seven original UTC+8 archives."""

import csv
import gzip
import io
import statistics
import zipfile
from collections import Counter, defaultdict
from decimal import Decimal

from core import CDN, DAY, ID, RANK_DAYS, H, emit, ms, read_json, require, sha

MINUTE = "instrument_name open high low close vol vol_ccy vol_quote open_time confirm"


def rows(raw, name, columns):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        require(z.namelist() == [name.removesuffix(".zip") + ".csv"], name)
        require(z.infolist()[0].file_size < 250000000, "archive exceeds limit")
        with z.open(z.namelist()[0]) as content:
            reader = csv.reader(io.TextIOWrapper(content, encoding="utf-8-sig"))
            require(next(reader) == columns.split(), f"unexpected header in {name}")
            yield from reader


def day_volume(date, source, compare=None):
    seen, errors, totals = defaultdict(set), Counter(), defaultdict(Decimal)
    a = ms(date) - 8 * H
    missing_flag = Counter()
    data = defaultdict(dict)
    differences = Counter()
    joined = Counter()
    for sym, o, h, l, c, v, b, q, t, confirmed in source:
        if not sym.endswith("-USDT-SWAP"):
            continue
        require(ID.fullmatch(sym), sym)
        stamp = int(t)
        if (
            stamp in seen[sym]
            or not a <= stamp < a + DAY
            or stamp % 60000
            or confirmed != "1"
        ):
            errors[sym] += 1
        seen[sym].add(stamp)
        missing_flag[sym] += confirmed != "1"
        op, hi, lo, cl, vol, base, quote = map(Decimal, (o, h, l, c, v, b, q))
        prices = (op, hi, lo, cl, vol, base, quote)
        if compare is None:
            data[sym][stamp] = prices
        elif stamp in compare[sym]:
            joined[sym] += 1
            differences[sym] += compare[sym][stamp] != prices
        if not (
            all(x.is_finite() for x in (op, hi, lo, cl, vol, base, quote))
            and 0 < lo <= min(op, cl) <= max(op, cl) <= hi
            and min(vol, base, quote) >= 0
            and bool(vol) == bool(base) == bool(quote)
        ):
            errors[sym] += 1
        else:
            totals[sym] += quote
    return (
        {s: (len(ts), errors[s], totals[s]) for s, ts in seen.items()},
        data,
        missing_flag,
        joined,
        differences,
    )


def ranked(days):
    require(set(days) == set(RANK_DAYS), "roster dates")
    data = []
    for sym in sorted(set().union(*days.values())):
        series = [days[d].get(sym, (0, 1, Decimal(0))) for d in RANK_DAYS]
        invalid = sum(n != 1440 or err != 0 or amount <= 0 for n, err, amount in series)
        data.append((sym, statistics.median(r[2] for r in series), invalid))
    data.sort(key=lambda item: (item[2] != 0, -item[1], item[0]))
    require(len(data) >= 30 and data[29][2] == 0, "insufficient pre-sample coverage")
    return [(i, s, v, e, int(i <= 30)) for i, (s, v, e) in enumerate(data, 1)]


def derive(folder, dest, first_only=False):
    sources = read_json(folder / "sources.json")
    monthly = read_json(folder / "monthly.json")["files"] if not first_only else {}
    first, days, report = {}, {}, []
    for d in RANK_DAYS:
        name = f"allswap-candlesticks-{d}.zip"
        meta = sources["files"][name]
        raw = (folder / name).read_bytes()
        require(
            meta["url"].startswith(CDN)
            and meta["url"].split("?")[0].endswith("/" + name)
            and len(raw) == meta["bytes"]
            and sha(raw) == meta["sha256"],
            name,
        )
        first[d], panel, dflags, _, _ = day_volume(d, rows(raw, name, MINUTE))
        if first_only:
            continue
        with gzip.open(folder / f"confirmed-{d}.csv.gz", "rt") as f:
            r = csv.reader(f)
            require(next(r) == MINUTE.split(), d)
            days[d], _, mflags, joined, diff = day_volume(d, r, panel)
        for sym in sorted(set(first[d]) | set(days[d])):
            dn, _, dv = first[d].get(sym, (0, 0, 0))
            mn, _, mv = days[d].get(sym, (0, 0, 0))
            report.append(
                (
                    d,
                    sym,
                    dn,
                    mn,
                    dflags[sym],
                    mflags[sym],
                    joined[sym],
                    diff[sym],
                    dv,
                    mv,
                    mv - dv,
                )
            )
        del panel
    head = "day symbol minutes errors quote_usdt"

    def flatten(data):
        return ((d, s, *data[d][s]) for d in RANK_DAYS for s in sorted(data[d]))

    emit(dest / "first_attempt.csv", head, flatten(first))
    if first_only:
        return
    historical = set().union(*first.values())
    require(set().union(*days.values()) <= historical, "month outside historical list")
    emit(dest / "daily.csv", head, flatten(days))
    emit(
        dest / "agreement.csv",
        "day symbol daily monthly daily_unconfirmed monthly_unconfirmed joined ohlcv_diff day_usdt month_usdt delta",
        report,
    )
    missing = []
    for sym in sorted(historical):
        key = sym + "-candlesticks-2023-12.zip"
        if key not in monthly:
            missing.append(sym)
        else:
            url = monthly[key]["url"]
            require(url.startswith(CDN) and url.split("?")[0].endswith("/" + key), key)
    emit(dest / "no_month.csv", "symbol", ((s,) for s in missing))
    require(not missing, "archive missing for a historical code")
    emit(
        dest / "ranking.csv",
        "rank symbol median_usdt invalid_days selected",
        ranked(days),
    )
