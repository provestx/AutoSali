"""Build the offline AutoSali ledger. HTML uses only embedded JSON, CSS and local JS."""

import base64
import csv
import gzip
import hashlib
import zlib
from collections import Counter
from itertools import groupby

from core import (
    EVAL,
    LOCAL,
    PARTS,
    ROOT,
    SIDES,
    TRAIN,
    H,
    json_file,
    read_json,
    records,
    require,
    save,
    sha,
)
from mac_lab import ProvMO as ml
from release_lab import REG

ACTIONS = {
    "open": "o",
    "close": "c",
    "flat": "f",
    "hold": "h",
    "reject_entry": "e",
    "reject_exit": "x",
    "reject_no_volume": "z",
    "reject_lot": "l",
}
HOURLY = [
    "feature",
    "requested",
    "delta",
    "position",
    "capacity",
    "open",
    "fill",
    "fee",
    "slip",
    "funding",
    "mark_close",
    "equity",
]


def number(value):
    if value == "":
        return None
    try:
        return int(value)
    except ValueError:
        try:
            return float(value)
        except ValueError:
            return value


def table(source):
    return [{k: number(v) for k, v in r.items()} for r in records(source)]


def history(file):
    """Window-level compression for fast local random access without a web server."""
    packed = {}
    checked = 0
    with gzip.open(file, "rt") as text:
        src = csv.reader(text)
        header = next(src)
        keys = [header.index(k) for k in HOURLY]
        for (s, w, m, mode), group in groupby(src, lambda r: tuple(r[:4])):
            if mode == "carry":
                continue
            events = list(group)
            require(
                len(events) == 120
                and all(
                    int(a[4]) == int(events[0][4]) + i * H for i, a in enumerate(events)
                ),
                ("timeline clock", s, w, m),
            )
            codes = "".join(ACTIONS[r[7]] for r in events)
            values = [[float(f"{float(r[i]):.10g}") for i in keys] for r in events]
            payload = ml._encode({"values": values})
            tag = s + "@" + w
            slot = packed.setdefault(tag, {})
            require(m not in slot, "duplicate timeline")
            slot[m] = [
                codes,
                base64.b64encode(zlib.compress(payload, 6)).decode("ascii"),
            ]
            checked += len(events)
    require(
        all(set(v) == set(SIDES) for v in packed.values()), "asymmetric event evidence"
    )
    return packed, checked


def scores(registry, part):
    model = read_json(registry / "model.json")
    x, y = (
        read_json(registry / f"{part}.{label}.json") for label in ("inputs", "targets")
    )
    samples = {}
    for a, b in zip(x["rows"], y["rows"], strict=True):
        require(a[:2] == b[:2], "history label")
        s = a[0].split("-")[0]
        outcome = b[3:] if b[2] == "ok" else []
        samples.setdefault(s, []).append(
            [a[1], a[2], b[2], ml._predict_row(model, a), outcome, a[3:]]
        )
    return {"scores": read_json(registry / f"{part}.metrics.json"), "samples": samples}


def build_summary(prepared, results, reg):
    data = {
        "phases": {},
        "estimator": {},
        "model": read_json(reg / "model.json"),
        "coverage": table(prepared / "coverage.csv"),
        "hours": HOURLY,
        "modelHash": sha((reg / "model.json").read_bytes()),
        "archiveHash": read_json(reg / "manifest.json")["data_version"],
    }
    for part in PARTS:
        p = PARTS[part]
        phase = data["phases"][part] = {
            "start": p.first,
            "stop": p.stop,
            "warmup": p.warm,
            "fit": p.training,
        }
        if part in EVAL:
            base = results / part
            phase["summary"] = read_json(base / "summary.json")
            phase["checks"] = read_json(base / "reconciliation.json")
            phase["timeline"], n = history(base / "hours.csv.gz")
            require(n == phase["checks"]["hours"]["reset"], "wrong number of actions")
            windows = table(base / "windows.csv")
            phase["columns"] = list(windows[0])
            phase["windows"] = [list(w.values()) for w in windows]
            require(len(phase["windows"]) == phase["summary"]["planned"], part)
            for w in windows:
                tag = w["symbol"] + "@" + str(w["window"])
                require(
                    (tag in phase["timeline"]) == (w["category"] != "training"),
                    ("window missing", part, tag),
                )
            phase["waits"] = table(base / "waits.csv")
            if not p.frozen:
                phase["carry"] = table(base / "continuous.csv")
        if part in ml.PARTS:
            data["estimator"][part] = scores(reg, part)
        if part in TRAIN:
            phase["training"] = read_json(reg / f"{part}.reference.json")["models"]
    data["gaps"] = {}
    for row in records(prepared / "gaps.csv"):
        key = row["part"] + "/" + row["symbol"]
        data["gaps"].setdefault(key, []).append(
            [row[k] for k in ("source", "reason", "start", "stop", "slots")]
        )
    return data


def digest_text(data):
    return (
        ml._encode(data)
        .decode("utf-8")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def render(payload, output):
    ui = ROOT / "ui"
    html = (ui / "index.html").read_text(encoding="utf-8")
    js = (ui / "ledger.js").read_text(encoding="utf-8").strip()
    css = (ui / "ledger.css").read_text(encoding="utf-8").strip()
    pin = base64.b64encode(hashlib.sha256(js.encode()).digest()).decode()
    for key, value in (
        ("@@PIN@@", pin),
        ("@@STYLES@@", css),
        ("@@SCRIPT@@", js),
        ("@@DATA@@", payload),
    ):
        require(html.count(key) == 1, key)
        html = html.replace(key, value)
    save(output, html.encode())


def summary(prepared, results, reg):
    phases = {p: read_json(results / p / "summary.json") for p in EVAL}
    checks = {p: read_json(results / p / "reconciliation.json") for p in EVAL}
    return {
        "software": "AutoSali",
        "model": "ProvMO",
        "version": "0.1",
        "research_only": True,
        "model_assessment": read_json(reg / "manifest.json")["evaluation"],
        "rule_diagnostics": phases,
        "planned_windows": sum(r["planned"] for r in phases.values()),
        "hours_by_phase": checks,
        "ledger_rows": sum(sum(v["hours"].values()) for v in checks.values()),
        "missing_minute_issues": dict(
            Counter(r["reason"] for r in records(prepared / "minute_failures.csv.gz"))
        ),
    }


if __name__ == "__main__":
    data = build_summary(ROOT / "prepared", ROOT / "results", REG)
    save(LOCAL / "ledger-data.json", digest_text(data).encode())
    json_file(LOCAL / "summary.json", summary(ROOT / "prepared", ROOT / "results", REG))
    print("window grids and independent labeled samples built")
