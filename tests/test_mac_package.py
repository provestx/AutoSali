import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest


@pytest.fixture
def source(tmp_path):
    root = Path(__file__).resolve().parents[1]
    mac = tmp_path / "macos"
    for folder in ("Scripts", "Tests", "Sources"):
        shutil.copytree(root / "macos" / folder, mac / folder)
    for name in ("verify.command", "Package.swift", "README.md"):
        shutil.copy(root / "macos" / name, mac / name)
    (tmp_path / "scripts").mkdir()
    shutil.copy(root / "scripts" / "package_mac.py", tmp_path / "scripts")
    return mac


def build(mac):
    return subprocess.run(
        [sys.executable, "scripts/package_mac.py"],
        cwd=mac.parent,
        capture_output=True,
        timeout=15,
        check=False,
    )


def test_only_expected_payload_and_no_overwrite(source):
    (source / "AutoSali-report-local.zip").write_bytes(b"local")
    (source / "Scripts" / ".env").write_bytes(b"local")
    (source / "Sources" / "report.json").write_bytes(b"local")
    assert build(source).returncode == 0
    path = source.parent / "dist" / "AutoSali-Mac-0.5.3.zip"
    original = path.read_bytes()
    with ZipFile(path) as files:
        prefix = "AutoSali-Mac-0.5.3/"
        assert files.testzip() is None
        manifest = files.read(prefix + "SHA256SUMS").decode().splitlines()
        assert len(manifest) + 1 == len(files.namelist())
        assert files.getinfo(prefix + "verify.command").external_attr >> 16 & 0o100
        for line in manifest:
            digest, name = line.split("  ", 1)
            data = files.read(prefix + name)
            assert data != b"local"
            assert hashlib.sha256(data).hexdigest() == digest
    assert build(source).returncode != 0
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "change",
    [{"mode": "live"}, {"orderAccess": True}, {"accountVerified": True}, {"account": {}}],
)
def test_no_account_in_review(source, change):
    review = source / "Sources" / "AutoSaliCore" / "Resources" / "review.json"
    review.write_text(json.dumps(json.loads(review.read_text()) | change))
    assert build(source).returncode != 0
    assert not (source.parent / "dist" / "AutoSali-Mac-0.5.3.zip").exists()


def test_no_links_to_external_swift_files(source):
    example = source.parent / "outside.swift"
    example.write_text("outside")
    (source / "Scripts" / "link.swift").symlink_to(example)
    assert build(source).returncode != 0
    assert not (source.parent / "dist" / "AutoSali-Mac-0.5.3.zip").exists()
