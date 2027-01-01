"""磁盘映像、更新选择与退出流程。临时库不接行情、账户或订单。"""

import hashlib
import importlib.util
import os
import plistlib
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from autosali import desktop, local
from autosali.settings import Rejected
from autosali.updates.archive import write
from autosali.updates.manager import Manager, inventory, write_files
from autosali.updates.payload import manifest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("package_dmg", ROOT / "scripts/package_dmg.py")
dmg = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dmg)


def test_launcher_bundle_pins_software_and_manifest(tmp_path):
    files = {
        name: (ROOT / name).read_bytes()
        for name in ("macos/Scripts/Info.plist", "scripts/desktop.sh", "scripts/mac.sh")
    }
    package = write(tmp_path, "AutoSali-" + local.VERSION, files)
    app = dmg.stage(tmp_path / "volume", package, ROOT / "start.command", ROOT / "README.md")
    contents = app / "Contents"
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    assert info["CFBundleIdentifier"] == "local.autosali.launcher" and info["LSUIElement"]
    assert info["AutoSaliPackageSHA256"] == hashlib.sha256(package.read_bytes()).hexdigest()
    assert info["AutoSaliManifestSHA256"] == hashlib.sha256(manifest(files)).hexdigest()
    assert (contents / "Resources/AutoSali.zip").read_bytes() == package.read_bytes()
    assert (contents / "Resources/desktop.sh").read_bytes() == files["scripts/desktop.sh"]
    assert (contents / "MacOS/AutoSali").stat().st_mode & stat.S_IXUSR
    assert "Terminal.app" not in files["scripts/desktop.sh"].decode()
    with pytest.raises(FileExistsError):
        dmg.stage(tmp_path / "volume", package, package, package)


def test_clt_without_swiftui_macros():
    sources = ROOT / "macos/Sources/AutoSali"
    for path in sources.glob("*.swift"):
        assert "@State " not in path.read_text()
    page = (sources / "ProvMOPage.swift").read_text()
    assert "UpdateControls(desk: desk, channel: .model)" in page
    assert "desk.current" not in page and "ReplayView" not in page


def test_finder_starts_only_verified_installed_release(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    versions = local.versions()
    base = versions / ("AutoSali-" + local.VERSION)
    base.mkdir(parents=True)
    home = local.private(tmp_path / "data")
    agent = Manager(home, base)
    assert agent.report()["desktop"]
    assert desktop.next_release(home, base) is None
    new = "0.7.0"
    folder = versions / ("AutoSali-" + new)
    folder.mkdir()
    data = {
        "pyproject.toml": b"x",
        "start.command": b"x",
        "uv.lock": b"x",
        "SOURCE_COMMIT.txt": b"a" * 40 + b"\n",
        "scripts/mac.sh": b"exit 1",
    }
    write_files(folder, {**data, "SHA256SUMS": manifest(data)})
    assert desktop.next_release(home, base) is None
    item = {"version": new, "path": str(folder), "hash": inventory(folder)}
    agent.commit("software", "模拟已确认安装", installed=item)
    assert desktop.next_release(home, base) == folder
    agent.commit("software", "模拟回退", installed={**item, "version": local.VERSION})
    assert desktop.next_release(home, base) is None
    agent.commit("software", "路径改变", installed={**item, "path": str(tmp_path)})
    with pytest.raises(Rejected):
        desktop.next_release(home, base)
    agent.commit("software", "文件改变", installed=item)
    (folder / "scripts/mac.sh").write_text("exit 0")
    with pytest.raises(Rejected):
        desktop.next_release(home, base)


def test_native_cache_rejects_changed_contents_and_symlinks(tmp_path):
    app = tmp_path / "AutoSali.app"
    app.mkdir()
    write_files(app, {"Contents/MacOS/AutoSali": b"binary", "Contents/Info.plist": b"test"})
    original = desktop.app_hash(app)
    (app / "Contents/MacOS/AutoSali").write_bytes(b"altered")
    assert desktop.app_hash(app) != original
    (app / "Contents/link").symlink_to(tmp_path)
    with pytest.raises(Rejected):
        desktop.app_hash(app)


def test_window_exit_closes_only_managed_local_services():
    pytest.importorskip("pgserver")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="desktop-") as folder:
        home = Path(folder)
        with (
            local.exclusive(home, "service.lock"),
            local.cluster(home) as dsn,
            local.services(home, dsn, "public", market=False, quiet=True) as procs,
        ):
            assert local.connected(home)
            with subprocess.Popen(
                [sys.executable, "-I", "-c", "pass"], stdin=subprocess.DEVNULL
            ) as window:
                desktop.wait_for_window(home, window, procs)
            assert procs[0].returncode == 0
        assert not local.connected(home)
        assert not (home / "pg16/postmaster.pid").exists()
        assert not (home / "control.sock").exists()
        with local.exclusive(home, "service.lock"):
            assert os.access(home, os.R_OK)
