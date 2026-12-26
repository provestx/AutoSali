import importlib.util
import plistlib
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/update.py"
spec = importlib.util.spec_from_file_location("update", SCRIPT)
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)


def release(root, version):
    (root / "macos/Scripts").mkdir(parents=True)
    (root / "start.command").write_text("exit 1")
    (root / "uv.lock").touch()
    (root / "pyproject.toml").write_text(f'version = "{version}"\n')
    (root / "macos/Scripts/Info.plist").write_bytes(
        plistlib.dumps({"CFBundleShortVersionString": version})
    )


def test_side_by_side_git_update(tmp_path, monkeypatch):
    root, repo = tmp_path / "旧 版", tmp_path / "远端"
    release(root, "0.3.9")
    release(repo, "0.3.10")

    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True)

    git("init", "-b", updater.BRANCH)
    git("add", ".")
    git("-c", "user.name=fixture", "-c", "user.email=test@example.invalid", "commit", "-m", "test")
    monkeypatch.setattr(updater, "REMOTE", repo.as_uri())
    dest = updater.update(root)
    assert dest == tmp_path / "AutoSali-0.3.10"
    assert updater.read_version(root) == (0, 3, 9)
    assert updater.read_version(dest) == (0, 3, 10)
    assert updater.update(dest) is None
    with pytest.raises(FileExistsError):
        updater.update(root)
    assert not list(tmp_path.glob(".AutoSali-*"))
    (dest / "pyproject.toml").write_text('version = "1.0.0"')
    with pytest.raises(ValueError):
        updater.read_version(dest)


def test_repository_versions_agree():
    from autosali.local import VERSION

    assert updater.read_version(SCRIPT.parents[1]) == tuple(map(int, VERSION.split(".")))
