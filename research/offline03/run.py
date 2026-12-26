"""AutoSali R03 · verify and replay the published experiment from public snapshots, offline."""

import argparse
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

from audit_model import audit
from core import (
    EVAL,
    INPUTS,
    LOCAL,
    PARTS,
    ROOT,
    TESTS,
    TRAIN,
    filehash,
    json_file,
    read_json,
    require,
    sha,
)
from dashboard import build_summary, digest_text, render, summary
from distribution import release
from integrity import check_all, same, snapshot, verify_inputs
from isolate import compare_reference, learned, models, staged
from mac_lab import ProvMO as pm
from mac_lab.model_store import PIN
from measures import measure
from quality import prepare
from release_lab import REG, assembled


def no_network(event, _args):
    if event.startswith("socket."):
        raise RuntimeError("offline replay forbids network I/O")


def check_html(generated, reference):
    """Only ignore deflate byte encoding differences between zlib versions."""
    if filehash(generated) == filehash(reference):
        return "byte-identical"

    def decoded(path):
        html = path.read_text(encoding="utf-8")
        before, _, tail = html.partition(
            '<script id="snapshot" type="application/json">'
        )
        source, _, after = tail.partition("</script>")
        payload = json.loads(source)
        for phase in payload["phases"].values():
            for methods in phase.get("timeline", {}).values():
                for slot in methods.values():
                    slot[1] = sha(
                        zlib.decompress(base64.b64decode(slot[1], validate=True))
                    )
        return (
            sha(before.encode()),
            sha(digest_text(payload).encode()),
            sha(after.encode()),
        )

    require(
        decoded(generated) == decoded(reference), "HTML or underlying series changed"
    )
    return "identical decoded series and UI"


def rebuild(folder):
    """Reconstruct every published result into a fresh workspace, never the sources."""
    folder.mkdir(exist_ok=False)
    prepared, fitted, ml, results, reg, releases = (
        folder / k
        for k in ("prepared", "models", "ml", "results", "registry", "releases")
    )
    print(
        "Reconstructing historical cohort, funding, coverage and gap evidence...",
        flush=True,
    )
    prepare(INPUTS, prepared)
    verify_inputs(prepared)
    print("All decoded coverage and cohort files matched.", flush=True)
    models(prepared, fitted)
    for part in TRAIN:
        name = part + ".json"
        require(filehash(fitted / name) == filehash(ROOT / "models" / name), part)
    learned("fit24", ml / "fit24")
    weights = ml / "fit24/model.json"
    model_hash = filehash(weights)
    require(model_hash == filehash(ROOT / "models/ProvMO-0.1.json"), "weights changed")
    print("Refitted ProvMO SHA-256", model_hash, flush=True)
    for part in EVAL:
        phase = PARTS[part]
        out = results / part
        staged(part, prepared, out, fitted / (phase.training + ".json"))
        measure(part, out)
        if phase.frozen:
            reference = compare_reference(part, out)
            json_file(out / "reference.json", reference)
            print("R02", part, "matched", reference, flush=True)
        if part in TESTS:
            learned(part, ml / part, weights)
    manifest = assembled(ml, results, reg)
    same(snapshot(reg), snapshot(REG), "reconstructed registry")
    package = release(reg, releases)
    same(snapshot(releases), snapshot(ROOT / "releases"), "portable model release")
    require(package == PIN[pm.VERSION], "release pin mismatch")
    verified = pm.verify(refit=True)
    require(
        verified["metrics_reproduced"] and verified["refit_byte_identical"],
        "refit failed",
    )
    report = summary(prepared, results, reg)
    json_file(results / "summary.json", report)
    same(
        snapshot(results, decoded=True),
        snapshot(ROOT / "results", decoded=True),
        "results",
    )
    print(
        "Recomputing features and scores from archived text prices at 36 digits...",
        flush=True,
    )
    decimal_audit = audit()
    expected = read_json(ROOT / "evidence/independent.json")
    for part, sample in decimal_audit["parts"].items():
        require(
            float(sample.pop("max_probability_difference")) < 1e-11,
            ("decimal check", part),
        )
        expected["parts"][part].pop("max_probability_difference")
    require(decimal_audit == expected, "independent scores changed")
    print("Reconstructing self-contained ledger...", flush=True)
    render(digest_text(build_summary(prepared, results, reg)), folder / "ledger.html")
    html = check_html(folder / "ledger.html", ROOT / "ledger.html")
    return {
        "ledger_rows": report["ledger_rows"],
        "planned_windows": report["planned_windows"],
        "registry_sha256": manifest,
        "model_sha256": model_hash,
        "zip_sha256": package,
        "ledger": html,
        "independently_checked_positions": decimal_audit["positions"],
        "independently_scored": decimal_audit["usable"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--checksums-only", action="store_true", help="仅核对快照完整性")
    group.add_argument(
        "--keep", action="store_true", help="完整复验成功后保留独立输出目录"
    )
    args = parser.parse_args()
    sys.addaudithook(no_network)
    if sys.version_info < (3, 12):
        parser.error("完整复验使用 Python 3.12 或更新版本")
    start = time.monotonic()
    count = check_all()
    raw = verify_inputs(ROOT / "prepared")
    print(
        f"Verified {count} R03 entries and {raw} source/reference entries (overlap allowed).",
        flush=True,
    )
    if args.checksums_only:
        return
    subprocess.run(
        [sys.executable, "-E", "-B", "-s", "-S", "-m", "unittest", "-q"],
        cwd=ROOT,
        check=True,
    )
    LOCAL.mkdir(exist_ok=True)
    require(
        not LOCAL.is_symlink() and LOCAL.resolve().parent == ROOT, "unsafe local folder"
    )
    with tempfile.TemporaryDirectory(dir=LOCAL, prefix="check-") as tmp:
        output = Path(tmp) / "rebuilt"
        report = rebuild(output)
        require(
            check_all() == count and verify_inputs(ROOT / "prepared") == raw,
            "source changed",
        )
        if args.keep:
            dest = LOCAL / ("verified-" + Path(tmp).name.removeprefix("check-"))
            require(not dest.exists(), "output already exists")
            os.rename(output, dest)
            print("Verified output", dest, flush=True)
    print(json.dumps(report, sort_keys=True, ensure_ascii=False), flush=True)
    print(f"AutoSali R03 offline audit PASSED in {time.monotonic() - start:.2f}s")


if __name__ == "__main__":
    main()
