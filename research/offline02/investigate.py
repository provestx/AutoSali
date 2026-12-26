"""Forensic checks for disputed slots. Never consumed by fitting or execution."""

import argparse
import csv
import datetime as dt
import gzip
import json
from decimal import Decimal
from urllib.parse import urlencode

from audit import candle, prices, verified
from collect import META, get
from common import API, INPUTS, PARTS, ROOT, H, bounds, js, require, table, utc


def targets(folder):
    indices = set()
    for name in ("unit_outliers.csv", "crosscheck_issues.csv"):
        with (folder / name).open() as f:
            for row in csv.DictReader(f):
                when = int(dt.datetime.fromisoformat(row["utc"]).timestamp() * 1000)
                indices.add((row["symbol"], when))
    return sorted(indices)


def url(sym, start):
    return (
        API
        + "market/history-candles?"
        + urlencode({"instId": sym, "bar": "1m", "after": start + H, "limit": 60})
    )


def download(folder):
    metadata = []
    for sym, t in targets(ROOT / "audit"):
        u = url(sym, t)
        data = get(u)
        metadata.append({**META[u], "body": data.decode()})
    js(folder / "minutes.json", metadata)


def check(folder, dest):
    metadata = json.loads((folder / "minutes.json").read_text())
    out = []
    pairs = targets(dest)
    require(len(pairs) == len(metadata), "incomplete minute investigation")
    archive = {}
    with gzip.open(INPUTS / "crosscheck/hourly.csv.gz", "rt") as f:
        for r in csv.DictReader(f):
            key = (r["symbol"], int(r["t"]))
            if r["source"] == "monthly" and key in pairs:
                archive[key] = r
    for (sym, t), source in zip(pairs, metadata, strict=True):
        require(source["url"] == url(sym, t), "wrong investigation page")
        result = json.loads(verified(source["body"].encode(), source))
        by_t = {}
        invalid = 0
        for row in result["data"]:
            stamp = int(row[0])
            if stamp < t:
                continue
            require(
                stamp < t + H and stamp % 60000 == 0 and stamp not in by_t,
                "bad minute time",
            )
            by_t[stamp] = row
            try:
                candle(row, "trade")
            except ValueError:
                invalid += 1
        part = next(p for p in PARTS if bounds(p)[0] <= t < bounds(p)[1])
        orig = prices(INPUTS, sym, "trade", part)[0].get(t)
        own = archive[sym, t]
        base = sum(Decimal(row[6]) for row in by_t.values()) if len(by_t) == 60 else ""
        out.append(
            (
                sym,
                utc(t),
                result["code"],
                len(by_t),
                invalid,
                own["minutes"],
                base,
                own["base"],
                orig.base if orig else "",
            )
        )
    table(
        dest / "spotchecks.csv",
        "symbol utc code rest_minutes rest_invalid archive_valid_minutes rest_minute_sum_base archive_sum_base api_hour_base",
        out,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--download", action="store_true")
    opts = parser.parse_args()
    if opts.download:
        download(ROOT / "local")
    else:
        parser.error("use run.py audit for offline verification")
