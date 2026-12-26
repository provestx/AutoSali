"""Read-only historical execution diagnostics for the sealed paper ledger."""

import csv
import gzip
import io
import itertools
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from statistics import median

from audit import prices
from common import INPUTS, ROOT, H, require, sha, table, utc
from summary import percentile

EVIDENCE = ROOT / "micro"

COLS = "case part symbol t window method lag action qty_base contract_size open"


def sample():
    with (ROOT / "diagnostics/minute_flags.csv").open() as f:
        flagged = {
            (r["part"], r["symbol"], r["utc"], r["method"], r["lag"])
            for r in csv.DictReader(f)
            if r["above_total"] == "1"
        }
    chosen = []
    for part in ["validation", "holdout"]:
        base = defaultdict(lambda: defaultdict(list))
        special = []
        with gzip.open(ROOT / "results" / part / "ledger.csv.gz", "rt") as f:
            for e in csv.DictReader(f):
                if not float(e["delta"]):
                    continue
                sym = e["symbol"]
                t = int(e["t"])
                if e["lag"] == "2":
                    base[sym][t].append(e)
                if (part, sym, utc(t), e["method"], e["lag"]) in flagged:
                    special.append(("flag", e))
        selected = []
        for sym in sorted(base):

            def rank(t, s=sym, p=part):
                return sha(f"R02|{p}|{s}|{t}".encode())

            selected.extend(("sample", e) for e in base[sym][min(base[sym], key=rank)])
        selected.extend(special)
        bars = {}
        for tag, e in selected:
            sym = e["symbol"]
            if sym not in bars:
                bars[sym] = prices(INPUTS, sym, "trade", part)[0]
            t = int(e["t"])
            lag = int(e["lag"])
            b = bars[sym][t - lag * H]
            chosen.append(
                (
                    tag,
                    part,
                    sym,
                    t,
                    e["window"],
                    e["method"],
                    lag,
                    e["action"],
                    e["delta"],
                    round(b.base / b.contracts, 10),
                    e["open"],
                )
            )
    return chosen


def samples():
    with (EVIDENCE / "sample.csv").open() as f:
        return list(csv.DictReader(f))


DELAYS = (0, 100, 1000)


def snapshot(raw, sym, t):
    """Return last visible book at each fixed cutoff, never the next update."""
    book = None
    last = None
    pending = list(DELAYS)
    output = {}

    def save(delay):
        if book is None:
            output[delay] = ("no_snapshot", None, [], [])
            return
        age = t + delay - last
        asks = sorted(book["asks"].items())
        bids = sorted(book["bids"].items(), reverse=True)
        status = "ok"
        if age > 1000:
            status = "stale"
        if not bids or not asks or bids[0][0] >= asks[0][0]:
            status = "invalid_book"
        output[delay] = (status, age, asks, bids)

    for line in io.BytesIO(raw):
        e = json.loads(line)
        stamp = int(e["ts"])
        require(
            e["instId"] == sym and (last is None or stamp >= last),
            "wrong or unordered L2 message",
        )
        require(stamp <= t + 1000, "unbounded evidence")
        while pending and stamp > t + pending[0]:
            save(pending.pop(0))
        if e["action"] == "snapshot":
            book = {"bids": {}, "asks": {}}
        else:
            require(e["action"] == "update", "unknown L2 message")
        last = stamp
        if book is None:
            continue
        for side, levels in book.items():
            for price, qty, *_ in e[side]:
                p, q = Decimal(price), Decimal(qty)
                require(p > 0 and q >= 0, "invalid price or quantity")
                if not q:
                    levels.pop(p, None)
                else:
                    levels[p] = q
    for delay in pending:
        save(delay)
    return output


def static_price(levels, lots):
    """Historical displayed depth only. No statement about execution priority."""
    total = Decimal(0)
    left = lots
    require(lots > 0, "empty quantity")
    for i, (price, size) in enumerate(levels, 1):
        take = min(size, left)
        total += price * take
        left -= take
        if not left:
            return total / lots, i
    return None, None


def analyze_case(intents, folder):
    first = intents[0]
    t = int(first["t"])
    sym = first["symbol"]
    rec = json.loads((folder / "record.json").read_text())
    raw = gzip.decompress((folder / "depth.jsonl.gz").read_bytes())
    require(
        sha(raw) == rec["decoded_sha256"] and raw.count(b"\n") == rec["messages"],
        "slice changed",
    )
    books = snapshot(raw, sym, t)
    ticks = rec.get("prints", [])
    require(
        all(
            t <= stamp < t + 60000 and Decimal(p) > 0 and Decimal(size) > 0
            for stamp, p, size, side in ticks
        ),
        "bad time/price",
    )
    require(all(l[0] <= r[0] for l, r in itertools.pairwise(ticks)), "unordered trades")
    wait = ticks[0][0] - t if ticks else ""
    first_px = ticks[0][1] if ticks else ""
    for r in intents:
        qty = Decimal(r["qty_base"])
        side = 1 if qty > 0 else -1
        op = Decimal(r["open"])
        unit = Decimal(r["contract_size"])
        lots = (abs(qty) / unit).to_integral_value()
        require(abs(lots - abs(qty) / unit) < Decimal("0.0000001"), "non-integral lot")
        volume = sum(Decimal(x[2]) for x in ticks) * unit if ticks else ""
        for delay in DELAYS:
            status, age, asks, bids = books[delay]
            bid = bids[0][0] if bids else ""
            ask = asks[0][0] if asks else ""
            best = asks if side == 1 else bids
            top = best[0][1] if best else ""
            vwap = n = bp = mid_bp = ""
            if status == "ok":
                px, k = static_price(best, lots)
                if px is None:
                    status = "insufficient"
                else:
                    vwap = px
                    n = k
                    bp = round(float(side * (px / op - 1) * 10000), 8)
                    mid_bp = round(float(side * (px * 2 / (bid + ask) - 1) * 10000), 8)
            yield (
                r["case"],
                r["part"],
                sym,
                utc(t),
                r["method"],
                r["action"],
                qty,
                unit,
                lots,
                op,
                wait,
                first_px,
                len(ticks),
                volume,
                delay,
                status,
                age,
                bid,
                ask,
                top,
                n,
                vwap,
                bp,
                mid_bp,
            )


HEAD = "case part symbol utc method action quantity unit lots open first_print_ms print_price prints minute_base lag_ms status age_ms bid ask top_lots levels vwap vs_open_bp vs_mid_bp"


def analyze(source, dest):
    grouped = defaultdict(list)
    for row in samples():
        grouped[row["symbol"] + "@" + row["t"]].append(row)
    lines = []
    minute_proof = {}
    with gzip.open(INPUTS / "crosscheck/hourly.csv.gz", "rt") as f:
        for r in csv.DictReader(f):
            tag = r["symbol"] + "@" + r["t"]
            if tag in grouped and r["source"] == "monthly":
                require(tag not in minute_proof, "duplicate minute record")
                minute_proof[tag] = r
    comparisons = []
    index = json.loads((source / "index.json").read_text())
    require(set(index) == set(grouped), "missing index entry")
    for key, intents in sorted(grouped.items()):
        record = json.loads((source / key / "record.json").read_text())
        for module, ref in index[key].items():
            if "url" in record[module]:
                require(ref["item"]["url"] == record[module]["url"], key)
        block = list(analyze_case(intents, source / key))
        lines.extend(block)
        row = block[0]
        archive = minute_proof.get(key, {})
        minute = archive.get("first_base", "")
        first_agrees = int(Decimal(row[11]) == row[9]) if row[11] else ""
        qty_agrees = int(Decimal(minute) == row[13]) if minute and row[13] != "" else ""
        comparisons.append(
            (
                row[0],
                row[1],
                row[2],
                row[3],
                row[9],
                row[11],
                row[10],
                first_agrees,
                row[13],
                minute,
                qty_agrees,
                record["messages"],
            )
        )
    table(
        dest / "ticks.csv",
        "case part symbol utc hour_open first_price first_ms price_agrees prints_base minute_base qty_agrees l2_messages",
        comparisons,
    )
    table(dest / "cases.csv", HEAD, lines)
    stats = []
    for part in ("validation", "holdout", "both"):
        for lag in DELAYS:
            subset = [
                r
                for r in lines
                if r[0] == "sample"
                and (part == "both" or r[1] == part)
                and r[14] == lag
            ]
            ok = [r for r in subset if r[15] == "ok"]
            times = {(r[2], r[3]): r[10] for r in subset if r[10] != ""}
            known = {(r[2], r[3]) for r in subset}
            gaps = [r[22] for r in ok]
            mids = [r[23] for r in ok]
            stats.append(
                (
                    part,
                    lag,
                    len(known),
                    len(times),
                    sum(x > 1000 for x in times.values()),
                    len(subset),
                    len(ok),
                    sum(d > 3 for d in gaps),
                    sum(m > 3 for m in mids),
                    round(median(gaps), 6) if gaps else "",
                    round(percentile(gaps, 0.9), 6) if gaps else "",
                    max(gaps, default=""),
                    round(median(mids), 6) if mids else "",
                    sum(r[20] > 1 for r in ok),
                )
            )
    table(
        dest / "summary.csv",
        "part lag_ms sampled_hours hours_with_prints first_after_1s intents ok above_3bp_open above_3bp_mid median_open_bp p90_open_bp worst_open_bp median_mid_bp multi_level",
        stats,
    )


if __name__ == "__main__":
    import sys
    import tempfile

    import run

    (ROOT / "local").mkdir(exist_ok=True)
    sys.addaudithook(run.offline)
    with tempfile.TemporaryDirectory(dir=ROOT / "local") as tmp:
        folder = Path(tmp)
        table(folder / "sample.csv", COLS, sample())
        require(
            (folder / "sample.csv").read_bytes()
            == (EVIDENCE / "sample.csv").read_bytes(),
            "sample changed",
        )
        analyze(EVIDENCE / "slices", folder / "output")
        run.compare(EVIDENCE / "output", folder / "output")
    print("PASS: archived trade and 400-level book checks reproduced")
