"""Hash-pinned resources. Never execute or write the historical checkout."""

import gzip
import hashlib

from core import INPUTS, R02, REF, ROOT, filehash, json_file, read_json, require

REF_SUM = "4778f053c3599c4903e636c302cb97dfe6c6f8ff4da78d73e9634a8b0349339a"


def references():
    src = REF / "SHA256SUMS"
    require(filehash(src) == REF_SUM, "wrong R02 archive manifest")
    selected = {"SHA256SUMS": REF_SUM}
    for line in src.read_text().splitlines():
        digest, name = line.split("  ", 1)
        if (
            name
            in (
                "inputs/cohort/ranking.csv",
                "inputs/crosscheck/hourly.csv.gz",
                "model.json",
            )
            or (
                name.startswith("results/")
                and name.endswith(("/ledger.csv.gz", "/windows.csv"))
            )
            or (name.startswith("audit/") and name.endswith("/funding.csv.gz"))
            or (
                name.startswith("inputs/")
                and name.endswith(".jsonl.gz")
                and name.split("/")[1] in {"train", "validation", "holdout"}
            )
        ):
            selected[name] = digest
    require(len(selected) == 191, ("R02 subset incomplete", len(selected)))
    return selected


def snapshot(folder, decoded=False):
    listing = {}
    for path in sorted(folder.rglob("*")):
        if not path.is_file():
            continue
        name = path.relative_to(folder).as_posix()
        require(
            not path.is_symlink() and path.resolve().is_relative_to(folder.resolve()),
            name,
        )
        if decoded and path.suffix == ".gz":
            with gzip.open(path, "rb") as stream:
                listing[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        else:
            listing[name] = filehash(path)
    return listing


def verify_refs():
    required = references()
    for name, digest in required.items():
        path = REF / name
        require(
            path.resolve().is_relative_to(REF) and filehash(path) == digest,
            ("original R02 file changed", name),
        )
    return required


def same(actual, expected, label):
    mismatches = sorted(
        k for k in actual.keys() | expected.keys() if actual.get(k) != expected.get(k)
    )
    require(not mismatches, (label, len(mismatches), mismatches[:5]))


def freeze(folder, inputs=INPUTS):
    lock = ROOT / "INPUTS.json"
    require(not lock.exists(), "input lock exists")
    json_file(
        lock,
        {
            "previous_commit": R02,
            "previous": verify_refs(),
            "inputs": snapshot(inputs),
            "prepared": snapshot(folder, decoded=True),
        },
    )


def verify_inputs(prepared=None):
    expected = read_json(ROOT / "INPUTS.json")
    require(expected["previous_commit"] == R02, "reference revision")
    same(verify_refs(), expected["previous"], "reference files")
    same(snapshot(INPUTS), expected["inputs"], "public archives")
    if prepared is not None:
        same(snapshot(prepared, decoded=True), expected["prepared"], "staged inputs")
    return len(expected["inputs"]) + len(expected["previous"])


def check_all():
    listing = ROOT / "SHA256SUMS"
    digests = {}
    for line in listing.read_text().splitlines():
        digest, name = line.split("  ", 1)
        path = ROOT / name
        require(
            name not in digests
            and path.resolve().is_relative_to(ROOT)
            and not path.is_symlink()
            and filehash(path) == digest,
            ("hash mismatch", name),
        )
        digests[name] = digest
    require(
        {"PROTOCOL.md", "INPUTS.json", "run.py", "results/summary.json", "ledger.html"}
        <= digests.keys(),
        "incomplete manifest",
    )
    return len(digests)
