"""Deterministically assemble the sealed, non-executable ProvMO registry in a new directory."""

import gzip
import json
import shutil

from core import (
    EVAL,
    INPUTS,
    PARTS,
    R02,
    REF,
    ROOT,
    TESTS,
    filehash,
    read_json,
    require,
    save,
    utc,
)
from mac_lab import ProvMO as pm

SNAPSHOT = "9630bb8248835c957c21b317d173408fcd8f0ba6"
FROZEN = "a593a61dc4c5301582125025d3086c716405f32a"
EVIDENCE = "00d7cf35cfbeb9f0637df3bebfe1ef501324b4cf"
REG = ROOT / "mac_lab/registry/ProvMO-0.1"


def provenance():
    pages = {}
    for p in pm.PARTS:
        for f in sorted((INPUTS / p).glob("*.trade.jsonl.gz")):
            key = f.relative_to(ROOT).as_posix()
            with gzip.open(f, "rt") as raw:
                sources = []
                for line in raw:
                    meta = json.loads(line)
                    meta.pop("body")
                    sources.append(meta)
            pages[key] = {"file_sha256": filehash(f), "pages": sources}
    return {
        "source": "OKX public 1H history-candles",
        "root": "https://github.com/provestx/autookx/tree/"
        + EVIDENCE
        + "/research/offline03",
        "source_commit": SNAPSHOT,
        "model_commit": FROZEN,
        "input_index_sha256": filehash(ROOT / "INPUTS.json"),
        "public_history": pages,
        "cohort_days": read_json(INPUTS / "cohort/sources.json")["files"],
        "cohort_months": read_json(INPUTS / "cohort/monthly.json")["files"],
        "cohort_2024": filehash(INPUTS / "cohort/ranking.csv"),
        "cohort_forward": filehash(REF / "inputs/cohort/ranking.csv"),
        "r02_commit": R02,
        "notes": "All measurements use archived hours. The monthly files confirm the pre-sample roster. See the full research bundle for original responses.",
    }


def assembled(ml, results, dest):
    dest.mkdir(parents=True, exist_ok=False)
    for p in pm.PARTS:
        for name in ["inputs", "targets", "metrics"] + (
            [] if p == "fit24" else ["rules"]
        ):
            shutil.copyfile(
                ml / p / (name + ".json"), dest / (p + "." + name + ".json")
            )
    shutil.copyfile(ml / "fit24/model.json", dest / "model.json")
    for k in ("fit24", "fit02"):
        save(
            dest / (k + ".reference.json"),
            pm._encode(read_json(ROOT / f"models/{k}.json")),
        )
    save(dest / "sources.json", pm._encode(provenance()))
    rule_summary = {}
    for p in EVAL:
        data = read_json(results / p / "summary.json")
        rule_summary[p] = {
            k: data[k]
            for k in (
                "planned",
                "training",
                "missing",
                "blocked",
                "active",
                "idle",
                "active_both",
                "settled",
                "marked_all",
            )
        }
        if p in TESTS:
            rule_summary[p]["continuous"] = data["continuous"]
            rule_summary[p]["retries"] = data["retries"]
    save(
        dest / "comparison.json",
        pm._encode(
            {
                "scope": "independent_simulated_rules_only",
                "methods": ["sign", "median"],
                "no_model_returns": True,
                "difference": "median minus sign, basis points",
                "phases": rule_summary,
            }
        ),
    )
    score = {}
    for p in pm.PARTS:
        metrics = read_json(dest / f"{p}.metrics.json")
        span = PARTS[p]
        score[p] = {
            "from_utc": utc(span.first),
            "until_utc": utc(span.stop),
            "usable": metrics["eligible"],
            "planned": metrics["planned"],
            "brier": metrics["candidate"]["brier"],
            "reference_brier": metrics["training_rate"]["brier"],
            "error_rate": metrics["candidate"]["error_rate"],
            "auc": metrics["candidate"]["auc"],
        }
    meta = {
        "format": 1,
        "product": "AutoSali",
        "frozen_at_utc": "2026-12-26T17:56:16Z",
        "compatibility": {
            "reader": "1.x",
            "training": "pooled_binary_logistic_l2",
            "min_python": "3.10",
            "main_app": "not_integrated",
        },
        "name": pm.NAME,
        "version": pm.VERSION,
        "state": "offline_candidate",
        "model_sha256": filehash(dest / "model.json"),
        "data_version": filehash(ROOT / "INPUTS.json"),
        "source_commit": SNAPSHOT,
        "training_commit": FROZEN,
        "evaluation_commit": EVIDENCE,
        "signature": {
            "input": [
                "symbol",
                "t_utc_ms",
                "status",
                "25 positive hourly close prices from t-26h to t-2h",
            ],
            "labels": ["symbol", "t_utc_ms", "status", "open at t", "close at t+23h"],
            "output": {
                "probability_up_24h": "float in [0,1] or null",
                "sample_id": "SYMBOL@YYYY-MM-DD",
                "status": "coverage code",
            },
            "missing": "ineligible input and target rows contain only the first three fields",
            "label": "price at t+24h strictly above opening at t",
        },
        "dependencies": ["CPython >=3.10", "POSIX", "standard library only"],
        "evaluation": score,
        "files": {
            f.name: {"bytes": f.stat().st_size, "sha256": filehash(f)}
            for f in sorted(dest.iterdir())
        },
    }
    require(
        meta["model_sha256"] == filehash(ROOT / "models/ProvMO-0.1.json"),
        "trained hash mismatch",
    )
    save(dest / "manifest.json", pm._encode(meta))
    return filehash(dest / "manifest.json")
