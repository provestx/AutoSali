"""Measure the read-only API in fresh Python processes, including a no-network check."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import resource
import statistics
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent


def _trial(job):
    def reject_network(event, args):
        if event.startswith("socket.") or event in ("subprocess.Popen", "os.system"):
            raise RuntimeError(
                "no network or child commands permitted inside a model trial"
            )

    sys.addaudithook(reject_network)
    start = time.perf_counter()
    cpu = time.process_time()
    sys.path.insert(0, str(BASE))
    import ProvMO as model

    calls = {
        "one": lambda: model.predict("holdout24", "BTC-USDT-SWAP@2024-09-01"),
        "evaluation": lambda: model.evaluate("holdout24"),
        "verify": model.verify,
        "retrain": lambda: model.verify(refit=True),
    }
    output = calls[job]()
    seconds = time.perf_counter() - start
    proc = time.process_time() - cpu
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform != "darwin":
        rss *= 1024
    result = {
        "time_s": round(seconds, 6),
        "cpu_s": round(proc, 6),
        "rss_bytes": int(rss),
        "result_sha256": hashlib.sha256(
            json.dumps(output, sort_keys=True).encode()
        ).hexdigest(),
    }
    if job == "retrain":
        result["byte_match"] = output["refit_byte_identical"]
    return result


def check(count, require_mac=False):
    is_mac = sys.platform == "darwin" and platform.machine() == "arm64"
    if require_mac and not is_mac:
        raise SystemExit("Local Apple Silicon macOS required for this check.")
    if sys.version_info < (3, 10):  # noqa: UP036
        raise SystemExit("Use Python 3.10 or newer.")
    report = {
        "python": platform.python_version(),
        "system": platform.system(),
        "machine": platform.machine(),
        "native_apple_silicon": is_mac,
        "repeat": count,
        "measure": "fresh interpreter process per call, timer includes import and validation, excludes Python startup",
        "network_guard": True,
        "jobs": {},
    }
    for name in ("one", "evaluation", "verify", "retrain"):
        runs = []
        for _ in range(count):
            r = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-B",
                    str(Path(__file__).resolve()),
                    "--trial",
                    name,
                ],
                text=True,
                capture_output=True,
                timeout=180,
                check=False,
            )
            if r.returncode:
                raise SystemExit(r.stderr)
            runs.append(json.loads(r.stdout))
        if len({r["result_sha256"] for r in runs}) != 1:
            raise ValueError("different outputs across fresh processes")
        report["jobs"][name] = {
            "median_s": round(statistics.median(r["time_s"] for r in runs), 6),
            "max_rss_bytes": max(r["rss_bytes"] for r in runs),
            "trials": runs,
        }
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, choices=(1, 3, 5), default=3)
    parser.add_argument("--require-arm-mac", action="store_true")
    parser.add_argument(
        "--trial",
        choices=("one", "evaluation", "verify", "retrain"),
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()
    print(
        json.dumps(
            _trial(args.trial)
            if args.trial
            else check(args.runs, args.require_arm_mac),
            indent=2,
            sort_keys=True,
        )
    )
