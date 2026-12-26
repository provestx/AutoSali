"""Shared constants. Timestamps are Unix milliseconds at UTC bar opens."""

import csv
import datetime as dt
import gzip
import hashlib
import io
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
INPUTS = ROOT / "inputs"
H = 3600000
DAY = H * 24
START = 1735689600000
PARTS = {"train": (0, 356), "validation": (356, 478), "holdout": (478, 600)}
RANK_DAYS = tuple(f"2024-12-{i}" for i in range(24, 31))
API = "https://www.okx.com/api/v5/"
CDN = "https://static.okx.com/cdn/okex/traderecords/"
MARKETS = {
    "trade": "market/history-candles",
    "mark": "market/history-mark-price-candles",
}


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def bounds(part):
    lo, hi = PARTS[part]
    return START + lo * DAY, START + hi * DAY


def utc(t):
    return (
        dt.datetime.fromtimestamp(t / 1000, dt.UTC).isoformat().replace("+00:00", "Z")
    )


def ms(day):
    date = dt.date.fromisoformat(day)
    return (date - dt.date(1970, 1, 1)).days * DAY


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def dump(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".partial")
    tmp.write_bytes(raw)
    tmp.replace(path)


def js(path, obj):
    dump(
        path,
        (json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode(),
    )


def table(path, fields, data):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(fields.split())
    w.writerows(data)
    raw = buf.getvalue().encode()
    if path.suffix == ".gz":
        raw = gzip.compress(raw, compresslevel=6, mtime=0)
    dump(path, raw)


def cohort(root=INPUTS):
    with (root / "cohort/ranking.csv").open() as f:
        rows = list(csv.DictReader(f))
    symbols = [row["symbol"] for row in rows if row["selected"] == "1"]
    require(len(set(symbols)) == len(symbols) == 30, "wrong cohort size")
    return symbols
