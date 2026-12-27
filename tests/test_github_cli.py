"""在隔离主目录中演练 Mac 的 gh 查找，不接触任何真实的程序或登录数据。"""

import os
import stat
import subprocess
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from test_model_source import DUMMY

from autosali.settings import Rejected
from autosali.updates import delivery, github_cli
from autosali.updates import model_source as ms


@pytest.fixture
def home(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "Mac 测试主目录"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setattr(github_cli.pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(root)))
    monkeypatch.setattr(github_cli, "SYSTEM", ())
    monkeypatch.setattr(ms, "sys", SimpleNamespace(platform="darwin"))
    # PATH、当前目录、环境令牌和配置覆盖都不能决定授权程序或账户。
    project = tmp_path / "project"
    project.mkdir()
    trap = project / "gh"
    trap.write_text("#!/bin/sh\nexit 9\n")
    trap.chmod(0o700)
    monkeypatch.chdir(project)
    monkeypatch.setenv("PATH", ".:" + str(project))
    monkeypatch.setenv("GH_TOKEN", DUMMY)
    monkeypatch.setenv("GITHUB_TOKEN", DUMMY)
    monkeypatch.setenv("GH_CONFIG_DIR", str(project))
    return root


def install(root):
    path = root / ".local/bin/gh"
    path.parent.mkdir(parents=True)
    path.write_text(
        "#!/bin/sh\n"
        'test "$PWD" = / || exit 11\n'
        'test "$PATH" = /usr/bin:/bin:/usr/sbin:/sbin || exit 12\n'
        'test -z "$GH_TOKEN$GITHUB_TOKEN$GH_CONFIG_DIR" || exit 13\n'
        'test "$*" = "auth token --hostname github.com" || exit 14\n'
        f"printf '%s\\n' '{DUMMY}'\n"
    )
    path.chmod(0o700)
    return path


def keychain(monkeypatch, status=44):
    real = subprocess.run
    calls = []

    def invoke(argv, **kw):
        calls.append(argv[0])
        assert kw["cwd"] == "/" and kw["env"] == github_cli.environment()
        assert DUMMY not in str((argv, kw))
        assert kw["stdin"] == kw["stderr"] == subprocess.DEVNULL
        if argv[0] == "/usr/bin/security":
            return SimpleNamespace(returncode=status, stdout=b"github_pat_" + DUMMY.encode())
        return real(argv, **kw)

    monkeypatch.setattr(ms.subprocess, "run", invoke)
    return calls


@pytest.mark.parametrize("linked", [True, False])
def test_user_gh_without_path_and_without_exposing_credential(home, monkeypatch, capsys, linked):
    path = install(home)
    target = path
    if linked:
        target = home / ".local/share/gh/v1/bin/gh"
        target.parent.mkdir(parents=True)
        path.rename(target)
        path.symlink_to("../share/gh/v1/bin/gh")
    calls = keychain(monkeypatch)
    assert ms._secret() == DUMMY
    assert calls == ["/usr/bin/security", str(target)]
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("status", [0, 1, 51])
def test_keychain_precedes_all_cli_discovery(home, monkeypatch, status):
    install(home)
    calls = keychain(monkeypatch, status)
    monkeypatch.setattr(github_cli, "executable", lambda: pytest.fail("禁止查找 gh"))
    if status == 0:
        assert ms._secret() == "github_pat_" + DUMMY
    else:
        with pytest.raises(Rejected, match="钥匙串"):
            ms._secret()
    assert calls == ["/usr/bin/security"]


@pytest.mark.parametrize(
    "unsafe",
    [
        "missing",
        "not_executable",
        "directory",
        "fifo",
        "write_other",
        "write_group",
        "setuid",
        "setgid",
        "wrong_owner",
        "writable_home",
        "writable_local",
        "writable_bin",
        "project_link",
        "project_in_local",
        "link_loop",
        "bin_link",
        "link_writable_target_parent",
        "spoof_home",
    ],
)
def test_unsafe_or_missing_local_gh_never_invoked(home, monkeypatch, unsafe):
    path = install(home)
    if unsafe in ("missing", "directory", "fifo", "project_link", "link_loop"):
        path.unlink()
        if unsafe == "directory":
            path.mkdir()
        elif unsafe == "fifo":
            os.mkfifo(path)
        elif unsafe == "project_link":
            path.symlink_to(Path.cwd() / "gh")
        elif unsafe == "link_loop":
            path.symlink_to(path)
    if unsafe == "wrong_owner":
        original = Path.lstat

        def foreign(p):
            info = original(p)
            if p == path:
                return SimpleNamespace(st_mode=info.st_mode, st_uid=os.getuid() + 100)
            return info

        monkeypatch.setattr(Path, "lstat", foreign)
    if unsafe == "not_executable":
        path.chmod(0o600)
    if unsafe == "write_group":
        path.chmod(0o770)
    if unsafe == "write_other":
        path.chmod(0o707)
    if unsafe in ("setuid", "setgid"):
        path.chmod(0o700 | (stat.S_ISUID if unsafe == "setuid" else stat.S_ISGID))
    if unsafe == "writable_bin":
        path.parent.chmod(0o777)
    if unsafe == "writable_local":
        path.parent.parent.chmod(0o770)
    if unsafe == "writable_home":
        home.chmod(0o770)
    if unsafe == "bin_link":
        path.parent.rename(home / ".local/alt")
        path.parent.symlink_to("alt")
    if unsafe == "project_in_local":
        target = home / ".local/project/gh"
        target.parent.mkdir()
        path.rename(target)
        path.symlink_to(target)
    if unsafe == "link_writable_target_parent":
        target = home / ".local/share/gh/bin/gh"
        target.parent.mkdir(parents=True)
        path.rename(target)
        target.parent.parent.chmod(0o777)
        path.symlink_to(target)
    if unsafe == "spoof_home":
        install(Path.cwd())
        monkeypatch.setenv("HOME", str(Path.cwd()))
    calls = keychain(monkeypatch)
    with pytest.raises(Rejected, match="安装位置") as exc:
        ms._secret()
    assert DUMMY not in str(exc.value) and calls == ["/usr/bin/security"]


def test_homebrew_only_accepts_installed_target(home, monkeypatch):
    prefix = home / "brew"
    monkeypatch.setattr(github_cli, "SYSTEM", (prefix,))
    entry = prefix / "bin/gh"
    entry.parent.mkdir(parents=True)
    target = prefix / "Cellar/gh/2.1/bin/gh"
    target.parent.mkdir(parents=True)
    entry.symlink_to("../Cellar/gh/2.1/bin/gh")
    install(home).rename(target)
    assert github_cli.executable() == str(target)
    entry.unlink()
    moved = prefix / "project/gh"
    moved.parent.mkdir()
    target.rename(moved)
    entry.symlink_to(moved)
    assert github_cli.executable() is None


def test_software_api_uses_only_selected_gh(home, monkeypatch):
    path = install(home)
    calls = []

    def invoke(argv, **kw):
        calls.append(argv[0])
        assert kw["cwd"] == "/" and kw["env"] == github_cli.environment()
        assert DUMMY not in str((argv, kw))
        assert argv == [
            str(path),
            "api",
            "--hostname",
            "github.com",
            "repos/provestx/AutoSali/branches/main",
        ]
        return SimpleNamespace(stdout=b'{"commit":{"sha":"example"}}')

    monkeypatch.setattr(delivery.httpx, "stream", lambda *a, **kw: nullcontext(httpx.Response(403)))
    monkeypatch.setattr(delivery.subprocess, "run", invoke)
    assert delivery.github_main("software") == {"sha": "example"}
    path.unlink()
    with pytest.raises(Rejected):
        delivery.github_main("software")
    assert calls == [str(path)]
