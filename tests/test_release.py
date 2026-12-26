import hashlib
import importlib.util
from pathlib import Path
from zipfile import ZipFile

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/package_release.py"
spec = importlib.util.spec_from_file_location("package_release", SCRIPT)
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


def test_excludes_local_files():
    for name in (
        ".env",
        "src/.env.py",
        "docs/reports/private.md",
        "foo.zip",
        "dist/file.sql",
        "macos/.build/main.swift",
        "run/control.sock",
        "var/foo.dump",
        "data/trades.csv",
        "tests/private-key.json",
        "scripts/local.log",
        "../README.md",
        "/src/main.py",
    ):
        assert not release.allowed(name)
    assert release.allowed("start.command") and release.allowed("src/autosali/sql/001_market.sql")


def test_reproducible_archive(tmp_path):
    items = {"说明.md": b"docs", "start.command": b"test"}
    a = release.write(tmp_path, "fixture", items)
    b = release.write(tmp_path / "next", "fixture", items)
    assert a.read_bytes() == b.read_bytes()
    with pytest.raises(FileExistsError):
        release.write(tmp_path, "fixture", items)
    with ZipFile(a) as archive:
        assert archive.testzip() is None
        assert (archive.getinfo("fixture/start.command").external_attr >> 16) & 0o100
        for row in archive.read("fixture/SHA256SUMS").decode().splitlines():
            digest, path = row.split("  ", maxsplit=1)
            assert hashlib.sha256(archive.read("fixture/" + path)).hexdigest() == digest
