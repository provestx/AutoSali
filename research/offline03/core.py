"""R03 shared schema, UTC clocks and deterministic local files. Standard library."""

from __future__ import annotations

import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent
REF = ROOT.parent / "offline02"
INPUTS = ROOT / "inputs"
LOCAL = ROOT / "local"
H = 3_600_000
DAY = 24 * H
SPAN = 5 * DAY
API = "https://www.okx.com/api/v5/"
CDN = "https://static.okx.com/cdn/okex/traderecords/"
PRICE = {"trade": "market/history-candles", "mark": "market/history-mark-price-candles"}
RANK_DAYS = tuple(f"2023-12-{i}" for i in range(24, 31))
R02 = "fe9808d8324d0753c13c718df58f24a1d3b52671"
SIDES = ("sign", "median")
ID = re.compile(r"[A-Z0-9]{1,32}-USDT-SWAP")


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def ms(iso):
    stamp = dt.datetime.fromisoformat(iso)
    require(stamp.tzinfo is None, iso)
    return int(stamp.replace(tzinfo=dt.UTC).timestamp()) * 1000


def utc(t):
    return (
        dt.datetime.fromtimestamp(t / 1000, dt.UTC).isoformat().replace("+00:00", "Z")
    )


@dataclass(frozen=True)
class Span:
    first: int
    stop: int
    warm: int
    training: str
    frozen: str = ""

    @property
    def start(self):
        return self.first - self.warm * H

    @property
    def hours(self):
        return (self.stop - self.start) // H

    @property
    def windows(self):
        return range(self.first, self.stop, SPAN)


PARTS = {
    "fit24": Span(ms("2024-01-01"), ms("2024-06-29"), 0, "fit24"),
    "validation24": Span(ms("2024-07-01"), ms("2024-08-30"), 48, "fit24"),
    "holdout24": Span(ms("2024-09-01"), ms("2024-12-10"), 48, "fit24"),
    "fit02": Span(ms("2025-01-01"), ms("2025-12-23"), 0, "fit02", "train"),
    "validation02": Span(ms("2025-12-25"), ms("2026-04-24"), 48, "fit02", "validation"),
    "holdout02": Span(ms("2026-04-26"), ms("2026-08-24"), 48, "fit02", "holdout"),
    "forward26": Span(ms("2026-09-02"), ms("2026-09-22"), 32, "fit02"),
}
NEW = tuple(p for p, s in PARTS.items() if not s.frozen)
EVAL = tuple(p for p, s in PARTS.items() if s.warm)
TESTS = tuple(p for p in EVAL if not PARTS[p].frozen)
TRAIN = ("fit24", "fit02")


def dates_for(parts):
    days = set()
    for name in parts:
        span = PARTS[name]
        lo = (span.start + 8 * H) // DAY
        hi = (span.stop - 1 + 8 * H) // DAY
        days.update(utc(d * DAY)[:10] for d in range(lo, hi + 1))
    return sorted(days)


def url_price(kind, sym, until, size):
    require(ID.fullmatch(sym) and kind in PRICE and 0 < size <= 300, "price request")
    return (
        API
        + PRICE[kind]
        + "?"
        + urlencode({"instId": sym, "bar": "1H", "after": until, "limit": size})
    )


def sha(buf):
    return hashlib.sha256(buf).hexdigest()


def filehash(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
    os.replace(f.name, path)


def json_file(path, data):
    save(
        path,
        (
            json.dumps(
                data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False
            )
            + "\n"
        ).encode(),
    )


def read_json(path):
    return json.loads(path.read_bytes())


def emit(path, names, rows):
    target = io.StringIO()
    out = csv.writer(target, lineterminator="\n")
    out.writerow(names.split() if isinstance(names, str) else names)
    out.writerows(rows)
    raw = target.getvalue().encode()
    save(
        path,
        gzip.compress(raw, compresslevel=6, mtime=0) if path.suffix == ".gz" else raw,
    )


def records(path):
    with (gzip.open if path.suffix == ".gz" else open)(
        path, "rt", encoding="utf-8", newline=""
    ) as f:
        yield from csv.DictReader(f)


def names(path):
    selected = [row["symbol"] for row in records(path) if row["selected"] == "1"]
    require(
        len(selected) == len(set(selected)) == 30
        and all(ID.fullmatch(s) for s in selected),
        path,
    )
    return selected
