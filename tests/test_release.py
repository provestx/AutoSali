import hashlib
import importlib.util
import subprocess
from pathlib import Path
from zipfile import ZipFile

import pytest

from autosali.updates import delivery, manager
from autosali.updates.payload import manifest, sha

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


def test_merged_repository_software_is_independent_of_research(
    tmp_path, monkeypatch, github_record
):
    """合并后的程序包、离线克隆清单和更新器应一致，原有检查仍生效。"""
    root = tmp_path / "合并候选"
    root.mkdir()
    app_research = "src/autosali/research/suite.py"
    paths = release.STANDALONE | release.DATA | {app_research}
    for name in paths:
        dest = root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes((release.ROOT / name).read_bytes())
    data = root / "research/offline03"
    data.mkdir(parents=True)
    (data / ".gitattributes").write_text("*.zip binary\n")
    # 文件数上限应只计算软件，避免研究归档增长后阻断更新。
    for index in range(1024):
        (data / f"sample-{index}.json").write_text("{}")

    def git(*args):
        return subprocess.run(["git", *args], cwd=root, capture_output=True, check=True)

    def commit():
        git("add", ".")
        git(
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-m",
            "test",
        )

    git("init", "-b", delivery.BRANCH["software"])
    commit()
    monkeypatch.setattr(release, "ROOT", root)
    monkeypatch.setitem(delivery.REMOTE, "software", root.as_uri())
    label, items = release.committed()
    assert set(items) == paths | {"SOURCE_COMMIT.txt"}
    assert manager.inventory(root) == sha(manifest(items))
    github_record(root)
    monkeypatch.setenv("GIT_COMMITTER_NAME", "test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "fixture@example.invalid")
    zip_path = release.write(tmp_path / "local", label, items)
    release.tag_release(zip_path, items)
    with pytest.raises(subprocess.CalledProcessError):
        release.tag_release(zip_path, items)
    local = zip_path.read_bytes()
    assert delivery.fetch("software", delivery.fetch("software")) == local
    (root / "unreviewed.txt").write_text("must reject")
    commit()
    with pytest.raises(ValueError, match="unreviewed.txt"):
        release.committed()
