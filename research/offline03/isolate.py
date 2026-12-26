"""Stage a minimal local worker and reconcile archived R02 outputs read-only."""

import os
import shutil
import subprocess
import sys
import tempfile
from itertools import zip_longest
from pathlib import Path

from accounting import close
from core import (
    INPUTS,
    LOCAL,
    PARTS,
    REF,
    ROOT,
    TRAIN,
    filehash,
    read_json,
    records,
    require,
)
from market import rates_file, raw_folder, symbols

FILES = (
    "phase.py",
    "core.py",
    "market.py",
    "cohort.py",
    "simulation.py",
    "accounting.py",
)


def staged(part, prepared, dest, model_file=None):
    p = PARTS[part]
    LOCAL.mkdir(exist_ok=True)
    require(not dest.exists(), "refusing to overwrite an existing phase")
    with tempfile.TemporaryDirectory(dir=LOCAL, prefix="split-") as tmp:
        work = Path(tmp)
        for name in FILES:
            shutil.copyfile(ROOT / name, work / name)
        data = work / "data"
        data.mkdir()
        source = raw_folder(INPUTS, part)
        roster = REF / "inputs/cohort" if p.training == "fit02" else prepared / "cohort"
        shutil.copyfile(roster / "ranking.csv", data / "ranking.csv")
        universe = symbols(INPUTS, part)
        for sym in universe:
            for k in ("trade", "mark") if p.warm else ("trade",):
                filename = f"{sym}.{k}.jsonl.gz"
                shutil.copyfile(source / filename, data / filename)
        if p.warm:
            require(model_file is not None, "a frozen model is required")
            locked = (
                REF / "model.json"
                if p.training == "fit02"
                else ROOT / "models/fit24.json"
            )
            require(filehash(locked) == filehash(model_file), "frozen threshold digest")
            shutil.copyfile(model_file, data / "model.json")
            shutil.copyfile(rates_file(prepared, part), data / "rates.csv.gz")
        else:
            require(model_file is None, "no model permitted while fitting")
        # -E/-s/-S prevent user packages and PYTHONPATH from introducing sibling modules.
        subprocess.run(
            [sys.executable, "-E", "-B", "-s", "-S", "phase.py", part],
            cwd=work,
            check=True,
            env={
                k: v
                for k, v in os.environ.items()
                if k in ("PATH", "LANG", "LC_ALL", "SystemRoot")
            },
        )
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(work / "out", dest)
    print("Isolated", part, "passed", flush=True)


def models(prepared, folder):
    for part in TRAIN:
        staged(part, prepared, folder / part)
        fitted = folder / part / "model.json"
        if part == "fit02":
            require(
                read_json(fitted) == read_json(REF / "model.json"),
                "R02 thresholds changed",
            )
        output = folder / (part + ".json")
        require(not output.exists(), "model exists")
        shutil.copyfile(fitted, output)


def compare_reference(part, output):
    frozen = PARTS[part].frozen
    require(frozen in ("validation", "holdout"), part)
    old = REF / "results" / frozen
    raw = (r for r in records(old / "ledger.csv.gz") if r["lag"] == "2")
    hours = 0
    for a, b in zip_longest(raw, records(output / "hours.csv.gz")):
        require(a and b and b["mode"] == "reset", "asymmetric ledger size")
        for name, value in a.items():
            if name == "lag":
                continue
            if name in ("symbol", "window", "t", "method", "direction", "action"):
                require(value == b[name], ("R02 event", hours, name, value, b[name]))
            else:
                require(
                    float(value) == float(b[name]),
                    ("R02 numeric change", hours, name, value, b[name]),
                )
        hours += 1
    n = 0
    original = (r for r in records(old / "windows.csv") if r["scenario"] == "base")
    for a, b in zip_longest(original, records(output / "paths.csv")):
        require(a and b, "asymmetric window count")
        for name in (
            "symbol",
            "window",
            "start",
            "method",
            "status",
            "failed_at",
            "hours",
            "fills",
            "rejects",
            "exit_rejects",
            "held_hours",
        ):
            require(a[name] == b[name], ("R02 path", n, name))
        if a["status"] == "ok":
            for name in ("gross", "fees", "slip", "funding", "turnover"):
                close(float(a[name]), float(b[name]), name)
            for metric in ("net", "dd"):
                close(100 * float(a[metric + "_pct"]), float(b[metric + "_bp"]), metric)
        else:
            require(not a["net_pct"] and not b["net_bp"], "imputed frozen return")
        n += 1
    require(n == 1440 and hours == 155520, (part, n, hours))
    return {"frozen_windows": n, "frozen_hours": hours}


def learned(part, dest, model_file=None):
    from core import json_file

    p = PARTS[part]
    LOCAL.mkdir(exist_ok=True)
    require(not dest.exists(), "refusing to overwrite ML output")
    with tempfile.TemporaryDirectory(dir=LOCAL, prefix="daily-") as tmp:
        folder = Path(tmp)
        for name in (
            "learn.py",
            "core.py",
            "market.py",
            "cohort.py",
            "mac_lab/ProvMO.py",
        ):
            shutil.copyfile(ROOT / name, folder / Path(name).name)
        data = folder / "data"
        data.mkdir()
        roster = symbols(INPUTS, part)
        rules = read_json(ROOT / "models" / (p.training + ".json"))
        require(set(roster) == set(rules["models"]), "eligibility mismatch")
        json_file(
            data / "rules.json", {s: rules["models"][s]["median"] for s in roster}
        )
        for s in roster:
            src = s + ".trade.jsonl.gz"
            shutil.copyfile(raw_folder(INPUTS, part) / src, data / src)
        if part == "fit24":
            require(model_file is None, "must learn weights from scratch")
        else:
            require(
                model_file is not None
                and filehash(model_file) == filehash(ROOT / "models/ProvMO-0.1.json"),
                "unfrozen candidate",
            )
            shutil.copyfile(model_file, data / "model.json")
        subprocess.run(
            [sys.executable, "-E", "-B", "-s", "-S", "learn.py", part],
            cwd=folder,
            check=True,
            env={
                k: v
                for k, v in os.environ.items()
                if k in ("PATH", "LANG", "LC_ALL", "SystemRoot")
            },
        )
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(folder / "out", dest)
    print("Isolated ProvMO", part, "passed", flush=True)
