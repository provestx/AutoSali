"""One-command offline acceptance, including a physically separated replay of each split."""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from common import ROOT, require
from run import digest


def command(folder, *args):
    subprocess.run([sys.executable, "-B", *args], cwd=folder, check=True)


def isolated(part):
    with tempfile.TemporaryDirectory(dir=ROOT / "local") as d:
        out = Path(d)
        index = json.loads((ROOT / "lock.json").read_text())
        for name in list(index) + ["lock.json"]:
            if name.startswith(("inputs/", "audit/")) and not name.startswith(
                ("inputs/cohort/", "inputs/" + part + "/", "audit/" + part + "/")
            ):
                continue
            dst = out / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, dst)
        require(
            sorted(x.name for x in (out / "inputs").iterdir())
            == sorted(["cohort", part]),
            "wrong input scope",
        )
        require(not (out / "results").exists(), "pre-existing results in sandbox")
        command(out, "run.py", part)
        produced = list((out / "local").glob(part + "-*"))
        require(len(produced) == 1, "missing stage output")
        if part == "train":
            require(
                digest(produced[0] / "model.json") == digest(ROOT / "model.json"),
                "training",
            )
        else:
            ref = ROOT / "results" / part
            actual = produced[0] / part
            names = {p.name for p in ref.iterdir()} - {"liquidity.csv"}
            require(names == {p.name for p in actual.iterdir()}, "stage files")
            for name in names:
                require(digest(actual / name) == digest(ref / name), name)
        print(f"PASS: {part} reproduced without any other split files", flush=True)


def checksums():
    manifest = (ROOT / "SHA256SUMS").read_text().splitlines()
    paths = set()
    for line in manifest:
        wanted, name = line.split("  ", 1)
        p = ROOT / name
        require(p.resolve().is_relative_to(ROOT) and name not in paths, name)
        with p.open("rb") as file:
            require(hashlib.file_digest(file, "sha256").hexdigest() == wanted, name)
        paths.add(name)
    require(
        {
            "model.json",
            "PROTOCOL.md",
            "lock.json",
            "README.md",
            "micro/sample.csv",
            "results/holdout/windows.csv",
            "results/validation/windows.csv",
        }
        <= paths,
        "incomplete checksums",
    )
    print("Verified", len(paths), "file checksums", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--isolation-only", action="store_true")
    parser.add_argument("--checksums-only", action="store_true")
    opts = parser.parse_args()
    (ROOT / "local").mkdir(exist_ok=True)
    if not opts.isolation_only:
        checksums()
        if opts.checksums_only:
            sys.exit(0)
        for args in [
            ("-m", "unittest", "-v"),
            ("run.py", "verify", "--deep"),
            ("diagnostics.py",),
            ("figures.py",),
            ("micro.py",),
        ]:
            command(ROOT, *args)
    for part in ("train", "validation", "holdout"):
        isolated(part)
    if not opts.isolation_only:
        checksums()
    print("PASS: offline acceptance complete")
