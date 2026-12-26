"""Build fresh AutoSali acceptance archives using only listed and verified files."""

import argparse
import os
import tempfile
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from core import LOCAL, REF, ROOT, filehash, require, sha
from integrity import check_all, verify_inputs, verify_refs

MAC = "AutoSali-ProvMO-0.1"
FULL = "AutoSali-R03"
MAC_NAMES = {
    "ProvMO.py",
    "check_local.py",
    "model_store.py",
    "check_store.py",
    "README.md",
}
MODEL_FILES = {"ProvMO-0.1.zip", "ProvMO-0.1.manifest.json", "ProvMO-0.1.sha256"}


def safe_name(name):
    path = PurePosixPath(name)
    require(
        name == str(path)
        and not path.is_absolute()
        and ".." not in path.parts
        and name not in ("", ".")
        and "\\" not in name
        and not any(ord(k) < 32 for k in name),
        "unsafe member name",
    )
    require(
        not {"local", "__pycache__", ".git", ".cache", ".env", ".DS_Store"}
        & set(path.parts),
        ("not a release file", name),
    )
    return name


def selection():
    check_all()
    verify_inputs(ROOT / "prepared")
    refs = verify_refs()
    listing = ROOT / "SHA256SUMS"
    current = {}
    for line in listing.read_text(encoding="utf-8").splitlines():
        digest, name = line.split("  ", 1)
        current[safe_name(name)] = (ROOT / name, digest)
    current["SHA256SUMS"] = (listing, filehash(listing))
    full = {"offline03/" + n: v for n, v in current.items()}
    full.update(
        {
            "offline02/" + safe_name(name): (REF / name, digest)
            for name, digest in refs.items()
        }
    )
    small = {name: current["mac_lab/" + name] for name in MAC_NAMES}
    small.update({name: current["releases/" + name] for name in MODEL_FILES})
    small.update(
        {
            n.removeprefix("mac_lab/"): v
            for n, v in current.items()
            if n.startswith("mac_lab/registry/ProvMO-0.1/") and n.endswith(".json")
        }
    )
    require(
        len(small) == len(MAC_NAMES) + len(MODEL_FILES) + 21,
        "standalone registry incomplete",
    )
    return small, full


def archive(path, base, files):
    require(not path.exists(), "archive already exists")
    hashes = {n: record[1] for n, record in sorted(files.items())}
    require("SHA256SUMS" not in hashes, "ambiguous root checksum")
    index = "".join(d + "  " + name + "\n" for name, d in hashes.items()).encode()
    hashes["SHA256SUMS"] = sha(index)
    with ZipFile(path, "x", compression=ZIP_DEFLATED) as z:
        for name, digest in hashes.items():
            item = ZipInfo(safe_name(base + "/" + name), (2026, 12, 26, 0, 0, 0))
            item.create_system = 3
            item.external_attr = 0o100600 << 16
            payload = index if name == "SHA256SUMS" else files[name][0].read_bytes()
            require(sha(payload) == digest, ("file changed", name))
            kind = (
                ZIP_STORED if name.endswith((".gz", ".zip", ".png")) else ZIP_DEFLATED
            )
            z.writestr(item, payload, compress_type=kind, compresslevel=6)
    with ZipFile(path) as z:
        require(
            z.namelist() == [base + "/" + n for n in hashes],
            "unexpected archive members",
        )
        for name, digest in hashes.items():
            require(sha(z.read(base + "/" + name)) == digest, ("readback failed", name))
    return filehash(path)


def deliver(out):
    require(
        not out.exists() and not out.is_symlink(), "select a fresh output directory"
    )
    small, full = selection()
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".assembling-") as tmp:
        dest = Path(tmp) / "packages"
        dest.mkdir()
        sums = []
        for base, contents in ((MAC, small), (FULL, full)):
            path = dest / (base + ".zip")
            digest = archive(path, base, contents)
            sums.append(f"{digest}  {path.name}\n")
            print(
                path.name,
                path.stat().st_size,
                "bytes",
                len(contents) + 1,
                "files",
                digest,
                flush=True,
            )
        (dest / "SHA256SUMS").write_text("".join(sums), encoding="ascii")
        require(not out.exists(), "output directory changed")
        os.rename(dest, out)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, default=LOCAL / "acceptance")
    deliver(cli.parse_args().output.absolute())
