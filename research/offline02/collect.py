"""Optional acquisition. Only the public OKX GET endpoints explicitly listed here."""

import argparse
import csv
import datetime as dt
import gzip
import io
import json
import statistics
import subprocess
import threading
import time
import zipfile
from collections import defaultdict
from concurrent import futures
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode

from common import (
    API,
    CDN,
    DAY,
    MARKETS,
    PARTS,
    RANK_DAYS,
    ROOT,
    START,
    H,
    bounds,
    cohort,
    dump,
    js,
    ms,
    require,
    sha,
    table,
    utc,
)

CACHE = ROOT / ".cache"
LOCK = threading.Lock()
LAST = {}
META = {}
LIMIT = {
    "public/market-data-history": 0.55,
    "market/history-candles": 0.16,
    "market/history-mark-price-candles": 0.24,
    "archives": 0.19,
}


def get(url):
    key = "archives" if url.startswith(CDN) else url.removeprefix(API).split("?")[0]
    require(key in LIMIT and (url.startswith((CDN, API))), url)
    cache = CACHE / sha(url.encode())
    side = cache.with_suffix(".json")
    if side.exists():
        meta = json.loads(side.read_text())
        data = cache.read_bytes()
        require(meta["url"] == url and sha(data) == meta["sha256"], "bad local cache")
        META[url] = meta
        return data
    for retry in range(5):
        with LOCK:
            pause = LAST.get(key, 0) + LIMIT[key] - time.monotonic()
            if pause > 0:
                time.sleep(pause)
            LAST[key] = time.monotonic()
        r = subprocess.run(
            [
                "curl",
                "-q",
                "-fsS",
                "--max-time",
                "45",
                "--max-filesize",
                "30000000",
                url,
            ],
            check=False,
            capture_output=True,
        )
        if not r.returncode:
            data = r.stdout
            if key == "archives":
                ok = zipfile.is_zipfile(io.BytesIO(data))
            else:
                try:
                    ok = json.loads(data)["code"] in ("0", "51001")
                except (KeyError, ValueError):
                    ok = False
            if ok:
                meta = {
                    "url": url,
                    "sha256": sha(data),
                    "bytes": len(data),
                    "retrieved": dt.datetime.now(dt.UTC).isoformat(),
                }
                dump(cache, data)
                js(side, meta)
                META[url] = meta
                return data
        time.sleep(2**retry)
    raise RuntimeError(
        f"public download failed {url} {r.stderr[:120]} {r.stdout[:100]}"
    )


def catalog(module, start, end, families="ANY"):
    aggr = "daily" if families == "ANY" else "monthly"
    q = {
        "module": module,
        "instType": "SWAP",
        "instFamilyList": families,
        "dateAggrType": aggr,
        "begin": ms(start),
        "end": ms(end),
    }
    url = API + "public/market-data-history?" + urlencode(q, safe=",")
    result = json.loads(get(url))
    require(result["code"] == "0", result)
    return url, {
        p["filename"]: p["url"]
        for x in result["data"][0]["details"]
        for p in x["groupDetails"]
    }


def rows(raw, name, columns):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        require(z.namelist() == [name[:-4] + ".csv"], z.namelist()[:3])
        require(z.infolist()[0].file_size < 250000000, "oversized CSV")
        with z.open(z.namelist()[0]) as content:
            reader = csv.reader(io.TextIOWrapper(content, encoding="utf-8-sig"))
            require(next(reader) == columns.split(), name)
            yield from reader


def rank_day(day, url, raw=None):
    name = f"allswap-candlesticks-{day}.zip"
    seen = defaultdict(set)
    volume = defaultdict(Decimal)
    defects = defaultdict(int)
    t0 = ms(day) - 8 * H
    columns = (
        "instrument_name open high low close vol vol_ccy vol_quote open_time confirm"
    )
    for sym, o, h, l, c, v, base, quote, ts, confirm in rows(
        get(url) if raw is None else raw, name, columns
    ):
        if not sym.endswith("-USDT-SWAP"):
            continue
        t = int(ts)
        if t in seen[sym] or not t0 <= t < t0 + DAY or t % 60000 or confirm != "1":
            defects[sym] += 1
        seen[sym].add(t)
        op, high, low, close, size, units, usdt = map(
            Decimal, (o, h, l, c, v, base, quote)
        )
        if not (
            0 < low <= min(op, close) <= max(op, close) <= high
            and min(size, units, usdt) >= 0
            and (size == 0) == (units == 0) == (usdt == 0)
        ):
            defects[sym] += 1
        volume[sym] += usdt
    return {s: (len(seen[s]), defects[s], volume[s]) for s in seen}


def rank(days):
    require(set(days) == set(RANK_DAYS), "missing cohort day")
    metrics = []
    for sym in sorted(set().union(*(d.keys() for d in days.values()))):
        records = [days[d].get(sym, (0, 1, Decimal(0))) for d in RANK_DAYS]
        bad = sum(n != 1440 or err != 0 or value <= 0 for n, err, value in records)
        median = statistics.median(r[2] for r in records)
        metrics.append((sym, median, bad))
    metrics.sort(key=lambda x: (x[2] != 0, -x[1], x[0]))
    require(len(metrics) >= 30 and not metrics[29][2], "less than 30 eligible")
    return [
        (i, sym, m, bad, int(i <= 30)) for i, (sym, m, bad) in enumerate(metrics, 1)
    ]


def select(root):
    folder = root / "cohort"
    api, links = catalog(2, RANK_DAYS[0], RANK_DAYS[-1])
    days = {}
    urls = [api]
    for day in RANK_DAYS:
        url = links[f"allswap-candlesticks-{day}.zip"]
        urls.append(url)
        days[day] = rank_day(day, url)
        dump(folder / (f"allswap-candlesticks-{day}.zip"), get(url))
        print(day, len(days[day]), flush=True)
    table(
        folder / "daily.csv",
        "day symbol minutes errors quote_usdt",
        ((d, s, *days[d][s]) for d in RANK_DAYS for s in sorted(days[d])),
    )
    table(
        folder / "ranking.csv",
        "rank symbol median_usdt invalid_days selected",
        rank(days),
    )
    js(folder / "sources.json", [META[u] for u in urls])
    print("cohort", cohort(root), flush=True)


def page_url(kind, sym, until, limit):
    return (
        API
        + MARKETS[kind]
        + "?"
        + urlencode({"instId": sym, "bar": "1H", "after": until, "limit": limit})
    )


def prices(root, sym, kind, part):
    start, stop = bounds(part)
    records = []
    cursor = stop
    while cursor > start:
        limit = min(300, (cursor - start) // H)
        url = page_url(kind, sym, cursor, limit)
        raw = get(url)
        result = json.loads(raw)
        records.append({**META[url], "body": raw.decode()})
        if result["code"] == "51001" or not result["data"]:
            break
        next_t = int(result["data"][-1][0])
        require(next_t < cursor and next_t % H == 0, "pagination stalled")
        cursor = next_t
    content = "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in records)
    dump(
        root / part / (sym + "." + kind + ".jsonl.gz"),
        gzip.compress(content.encode(), mtime=0),
    )
    print(part, kind, sym, len(records), result["code"], flush=True)


def dates():
    return [utc(START + i * DAY)[:10] for i in range(601)]


def daily_catalog():
    all_dates = dates()
    urls = []
    files = {}
    for start in range(0, len(all_dates), 10):
        ds = all_dates[start : start + 10]
        api, group = catalog(3, ds[0], ds[-1])
        files.update(group)
        urls.append(api)
    return urls, files


def monthly_catalog(symbols):
    months = sorted({d[:7] for d in dates()})
    urls = []
    files = {}
    for start in range(0, len(months), 10):
        mslice = months[start : start + 10]
        for j in range(0, len(symbols), 5):
            families = ",".join(sym.removesuffix("-SWAP") for sym in symbols[j : j + 5])
            api, group = catalog(3, mslice[0] + "-01", mslice[-1] + "-01", families)
            files.update(group)
            urls.append(api)
    return urls, files


def funding(root, mode):
    folder = root / "archives"
    if mode == "daily":
        urls, files = daily_catalog()
    else:
        urls, files = monthly_catalog(cohort(root))
    print(mode, len(files), "catalogued", flush=True)
    ordered = sorted(files.items())

    def one(pair):
        name, url = pair
        require(
            name.endswith(".zip")
            and "fundingrates" in name
            and Path(name).name == name,
            name,
        )
        return name, get(url)

    with futures.ThreadPoolExecutor(3) as pool:
        contents = io.BytesIO()
        with zipfile.ZipFile(contents, mode="w", compression=zipfile.ZIP_STORED) as z:
            for i, (name, data) in enumerate(pool.map(one, ordered)):
                z.writestr(zipfile.ZipInfo(name), data)
                if not i % 100:
                    print(mode, i, flush=True)
    dump(folder / (mode + ".zip"), contents.getvalue())
    js(
        folder / (mode + ".json"),
        {
            "catalogs": [META[u] for u in urls],
            "files": {name: META[url] for name, url in ordered},
        },
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["select", "daily", "monthly", "prices"])
    parser.add_argument("--out", type=Path, default=ROOT / "local" / "acquisition")
    args = parser.parse_args()
    require(
        args.out.resolve().is_relative_to(ROOT / "local"),
        "use local/ for re-acquisition",
    )
    if args.stage == "select":
        select(args.out)
    elif args.stage == "prices":
        with futures.ThreadPoolExecutor(5) as pool:
            jobs = [
                pool.submit(prices, args.out, s, k, p)
                for s in cohort(args.out)
                for p in PARTS
                for k in MARKETS
            ]
            for job in futures.as_completed(jobs):
                job.result()
    else:
        funding(args.out, args.stage)


if __name__ == "__main__":
    main()
