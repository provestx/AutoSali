"""Offline entry point. Refuses to write over snapshots, code or frozen outputs."""

import argparse
import gzip
import json
import sys
import tempfile
from pathlib import Path

import audit
import crosscheck
import engine
import investigate
import reconcile
import summary
from common import INPUTS, ROOT, js, require, sha

FROZEN = ROOT / "results"


def offline(event, args):
    if event in {
        "socket.connect",
        "socket.getaddrinfo",
        "subprocess.Popen",
        "os.system",
    }:
        raise RuntimeError(
            "offline replay forbids outbound requests and child processes"
        )


def digest(path):
    raw = path.read_bytes()
    return sha(gzip.decompress(raw) if path.suffix == ".gz" else raw)


def check_files(lines, root):
    count = 0
    for name, value in lines.items():
        p = root / name
        require(p.is_file() and digest(p) == value, "changed or missing: " + name)
        count += 1
    return count


def fingerprints(folder):
    return {
        p.relative_to(folder).as_posix(): digest(p)
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def compare(expected, actual):
    a = fingerprints(expected)
    b = fingerprints(actual)
    require(a == b, [k for k in sorted(a.keys() | b.keys()) if a.get(k) != b.get(k)])


def verify_inputs(part):
    # Hash the permitted data only. In particular, no holdout reads during fitting or validation.
    expected = json.loads((ROOT / "lock.json").read_text())
    if part in ("train", "validation", "holdout"):
        prefix = ("inputs/cohort/", "inputs/" + part + "/", "audit/" + part + "/")
        expected = {
            k: v
            for k, v in expected.items()
            if not k.startswith(("inputs/", "audit/")) or k.startswith(prefix)
        }
    return check_files(expected, ROOT)


def run_audit(dest, deep):
    audit.verify_ranking(INPUTS, deep)
    audit.reconcile(INPUTS, dest)
    audit.coverage(INPUTS, dest)
    crosscheck.check(INPUTS, INPUTS / "crosscheck", dest)
    investigate.check(INPUTS / "crosscheck", dest)


def run_train(folder):
    model = engine.train(INPUTS)
    require(model == json.loads((ROOT / "model.json").read_text()), "training mismatch")
    js(folder / "model.json", model)


def run_split(part, dest, audit_folder):
    frozen = json.loads((ROOT / "model.json").read_text())
    engine.evaluate(part, frozen, dest, INPUTS, audit_folder)
    folder = dest / part
    summary.summarize(folder)
    reconcile.reconcile(folder, part, frozen, INPUTS, audit_folder)


def postcheck(folder):
    for part in ("validation", "holdout"):
        crosscheck.liquidity(INPUTS / "crosscheck", folder / part)


def main():
    sys.addaudithook(offline)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "stage",
        choices=["audit", "train", "validation", "holdout", "verify"],
        nargs="?",
        default="verify",
    )
    parser.add_argument(
        "--deep",
        action="store_true",
        help="also reconstruct every pre-sample minute total",
    )
    args = parser.parse_args()
    local = ROOT / "local"
    local.mkdir(exist_ok=True)
    print("Inputs verified:", verify_inputs(args.stage), flush=True)
    if args.stage != "verify":
        folder = Path(tempfile.mkdtemp(prefix=args.stage + "-", dir=local))
        if args.stage == "audit":
            run_audit(folder, args.deep)
            compare(ROOT / "audit", folder)
        elif args.stage == "train":
            run_train(folder)
        else:
            run_split(args.stage, folder, ROOT / "audit")
        print("Offline stage passed:", folder)
        return
    with tempfile.TemporaryDirectory(dir=local) as tmp:
        folder = Path(tmp)
        run_audit(folder / "audit", args.deep)
        compare(ROOT / "audit", folder / "audit")
        print("Archive and coverage checks passed", flush=True)
        run_train(folder)
        for part in ("validation", "holdout"):
            run_split(part, folder / "results", folder / "audit")
            print("Independent ledger check passed:", part, flush=True)
        postcheck(folder / "results")
        compare(FROZEN, folder / "results")
    print("PASS: every frozen output reproduced (gzip compared by decoded bytes)")


if __name__ == "__main__":
    main()
