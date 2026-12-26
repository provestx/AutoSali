"""Optional historical acquisition. No keys, no commands outside public HTTP GET.
Only writes .cache/ and local/acquired/. Never invoked by offline acceptance.
"""

import argparse
import csv
import datetime as dt
import gzip
import io
import json
import subprocess
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock
from urllib.parse import urlencode, urlparse

from cohort import MINUTE, derive, rows
from core import (
    API,
    CDN,
    LOCAL,
    NEW,
    PARTS,
    PRICE,
    RANK_DAYS,
    REF,
    ROOT,
    H,
    dates_for,
    json_file,
    ms,
    names,
    read_json,
    records,
    require,
    save,
    sha,
    url_price,
)

CACHE = ROOT / ".cache"
SINK = LOCAL / "acquired"
GATE = Lock()
LAST = {}
HISTORY = "public/market-data-history"
DELAY = {HISTORY: 0.57, PRICE["trade"]: 0.18, PRICE["mark"]: 0.24, "zip": 0.20}


def get(url):
    parsed = urlparse(url)
    archive = url.startswith(CDN)
    key = "zip" if archive else url.split("?")[0].removeprefix(API)
    require(
        parsed.scheme == "https"
        and not parsed.fragment
        and not parsed.params
        and (
            archive
            and parsed.path.endswith(".zip")
            and ".." not in parsed.path
            or url.startswith(API)
            and key in DELAY
            and key != "zip"
        ),
        "not a public history source",
    )
    path = CACHE / sha(url.encode())
    side = path.with_suffix(".json")
    if side.exists():
        buf = path.read_bytes()
        meta = read_json(side)
        require(meta["url"] == url and meta["sha256"] == sha(buf), "cache digest")
        return buf, meta
    for attempt in range(5):
        with GATE:
            duration = LAST.get(key, 0) + DELAY[key] - time.monotonic()
            if duration > 0:
                time.sleep(duration)
            LAST[key] = time.monotonic()
        result = subprocess.run(
            [
                "curl",
                "-q",
                "-fsS",
                "--proto",
                "=https",
                "--max-time",
                "55",
                "--max-filesize",
                "35000000",
                url,
            ],
            check=False,
            capture_output=True,
        )
        if not result.returncode:
            buf = result.stdout
            try:
                ok = (
                    zipfile.is_zipfile(io.BytesIO(buf))
                    if archive
                    else json.loads(buf)["code"] in ("0", "51001")
                )
            except (ValueError, KeyError):
                ok = False
            if ok:
                meta = {
                    "url": url,
                    "bytes": len(buf),
                    "sha256": sha(buf),
                    "retrieved": dt.datetime.now(dt.UTC).isoformat(),
                }
                save(path, buf)
                json_file(side, meta)
                return buf, meta
        if attempt < 4:
            time.sleep(2**attempt)
    raise RuntimeError(
        f"public market data unavailable {url} {result.stderr[:120]} {result.stdout[:80]}"
    )


def catalog(module, first, last, symbols=()):
    family = ",".join(s.removesuffix("-SWAP") for s in symbols) if symbols else "ANY"
    args = {
        "module": module,
        "instType": "SWAP",
        "instFamilyList": family,
        "dateAggrType": "monthly" if symbols else "daily",
        "begin": ms(first),
        "end": ms(last),
    }
    buf, meta = get(API + HISTORY + "?" + urlencode(args, safe=","))
    data = json.loads(buf)
    require(data["code"] == "0" and len(data["data"]) == 1, meta["url"])
    files = {}
    for detail in data["data"][0]["details"]:
        for info in detail["groupDetails"]:
            name, url = info["filename"], info["url"]
            require(
                Path(name).name == name
                and url.startswith(CDN)
                and url.split("?")[0].endswith("/" + name)
                and name not in files,
                name,
            )
            files[name] = url
    return files, meta


def recover_months(dest):
    symbols = sorted({r["symbol"] for r in records(dest / "first_attempt.csv")})
    catalogs = []
    files = {}
    for group in chunks(symbols, 5):
        found, meta = catalog(2, "2023-12-01", "2023-12-01", group)
        require(
            set(found) <= {f"{s}-candlesticks-2023-12.zip" for s in group},
            "monthly minute names",
        )
        files.update(found)
        catalogs.append(meta)
    print("Monthly archives found", len(files), "out of", len(symbols), flush=True)
    ordered = sorted(files)
    streams = {d: io.StringIO() for d in RANK_DAYS}
    writers = {
        d: csv.writer(stream, lineterminator="\n") for d, stream in streams.items()
    }
    for w in writers.values():
        w.writerow(MINUTE.split())
    report = {}
    lo = ms(RANK_DAYS[0]) - 8 * H
    hi = ms(RANK_DAYS[-1]) + 16 * H
    with ThreadPoolExecutor(4) as pool:
        for j, (name, (buf, meta)) in enumerate(
            zip(ordered, pool.map(get, [files[n] for n in ordered]), strict=True)
        ):
            report[name] = meta
            for row in rows(buf, name, MINUTE):
                stamp = int(row[-2])
                if lo <= stamp < hi:
                    require(name == row[0] + "-candlesticks-2023-12.zip", name)
                    writers[RANK_DAYS[(stamp - lo) // (24 * H)]].writerow(row)
            if j % 25 == 0:
                print("Processed confirmed slices", j + 1, flush=True)
    for date, stream in streams.items():
        save(
            dest / ("confirmed-" + date + ".csv.gz"),
            gzip.compress(stream.getvalue().encode(), compresslevel=5, mtime=0),
        )
    json_file(dest / "monthly.json", {"files": report, "catalogs": catalogs})


def roster():
    dest = SINK / "cohort"
    files, meta = catalog(2, RANK_DAYS[0], RANK_DAYS[-1])
    report = {}
    for d in RANK_DAYS:
        name = f"allswap-candlesticks-{d}.zip"
        buf, report[name] = get(files[name])
        save(dest / name, buf)
    json_file(dest / "sources.json", {"files": report, "catalogs": [meta]})
    derive(dest, dest, first_only=True)
    recover_months(dest)
    derive(dest, dest)
    print("Selected", names(dest / "ranking.csv"), flush=True)


def roster_for(part):
    path = SINK / "cohort" if PARTS[part].training == "fit24" else REF / "inputs/cohort"
    return names(path / "ranking.csv")


def page_set(job):
    part, sym, kind = job
    span = PARTS[part]
    stop = span.stop
    pages = []
    while stop > span.start:
        url = url_price(kind, sym, stop, min(300, (stop - span.start) // H))
        buf, meta = get(url)
        payload = json.loads(buf)
        pages.append(dict(**meta, body=buf.decode()))
        if payload["code"] == "51001" or not payload["data"]:
            break
        cursor = int(payload["data"][-1][0])
        require(cursor < stop and cursor % H == 0, "cursor")
        stop = cursor
    content = "".join(json.dumps(p, separators=(",", ":")) + "\n" for p in pages)
    save(
        SINK / part / f"{sym}.{kind}.jsonl.gz", gzip.compress(content.encode(), mtime=0)
    )
    return len(pages)


def prices():
    work = [(p, s, k) for p in NEW for s in roster_for(p) for k in PRICE]
    total = 0
    with ThreadPoolExecutor(5) as pool:
        for i, n in enumerate(pool.map(page_set, work), 1):
            total += n
            if i % 10 == 0:
                print("series", i, "of", len(work), "pages", total, flush=True)


def chunks(seq, n):
    for j in range(0, len(seq), n):
        yield seq[j : j + n]


def funding(mode):
    files = {}
    catalogs = []
    for parts in (NEW[:3], NEW[3:]):
        dates = dates_for(parts)
        if mode == "daily":
            queries = [(ds[0], ds[-1], []) for ds in chunks(dates, 10)]
        else:
            months = sorted({d[:7] + "-01" for d in dates})
            queries = [
                (m[0], m[-1], group)
                for m in chunks(months, 10)
                for group in chunks(roster_for(parts[0]), 5)
            ]
        for a, b, syms in queries:
            f, meta = catalog(3, a, b, syms)
            require(not (set(f) & set(files)), "overlap in catalog")
            files.update(f)
            catalogs.append(meta)
    print(mode, "files", len(files), flush=True)
    bundle = io.BytesIO()
    metas = {}
    ordered = sorted(files)
    with zipfile.ZipFile(bundle, "w") as archive, ThreadPoolExecutor(4) as pool:
        for name, (data, meta) in zip(
            ordered, pool.map(get, [files[k] for k in ordered]), strict=True
        ):
            require("-fundingrates-" in name, name)
            metas[name] = meta
            archive.writestr(zipfile.ZipInfo(name), data)
    save(SINK / "funding" / (mode + ".zip"), bundle.getvalue())
    json_file(
        SINK / "funding" / (mode + ".json"), {"files": metas, "catalogs": catalogs}
    )
    print(mode, "complete", flush=True)


def archive_evidence():
    """A separate source check for REST gaps. These records never reach the model."""
    from market import price_series

    catalogs, saved, requests = [], {}, []
    for parts in (NEW[:3], NEW[3:]):
        absent = [
            s
            for s in roster_for(parts[0])
            if any(
                len(price_series(SINK / p, p, s, k)[0]) != PARTS[p].hours
                for p in parts
                for k in PRICE
            )
        ]
        months = sorted({d[:7] + "-01" for d in dates_for(parts)})
        for month in chunks(months, 10):
            for group in chunks(absent, 5):
                requests.extend((s, m[:7]) for s in group for m in month)
                files, meta = catalog(2, month[0], month[-1], group)
                catalogs.append(meta)
                for name, url in sorted(files.items()):
                    require(
                        name
                        in {
                            s + "-candlesticks-" + m[:7] + ".zip"
                            for s in group
                            for m in month
                        },
                        name,
                    )
                    raw, saved[name] = get(url)
                    save(SINK / "presence" / name, raw)
    json_file(
        SINK / "presence" / "sources.json",
        {"catalogs": catalogs, "files": saved, "requested": requests},
    )
    print("Missing-price archive evidence", len(saved), "of", len(requests), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "stage", choices=("roster", "prices", "daily", "monthly", "presence", "all")
    )
    arg = parser.parse_args().stage
    if arg in ("roster", "all"):
        roster()
    if arg in ("prices", "all"):
        prices()
    for mode in ("daily", "monthly"):
        if arg in (mode, "all"):
            funding(mode)
    if arg in ("presence", "all"):
        archive_evidence()
