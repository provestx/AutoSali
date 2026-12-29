"""用真实的 Git 部分克隆和更新入口演练增量。仅签名接口及指定故障使用夹具。"""

import json
import os
import subprocess
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from test_update import release

from autosali import local
from autosali.settings import Rejected
from autosali.updates import __main__ as entry
from autosali.updates import delivery, manager, reads
from autosali.updates.archive import package
from autosali.updates.incremental import SOURCE, SUMS, blob_id, checked_files
from autosali.updates.manager import Manager, inventory, write_files
from autosali.updates.payload import manifest, sha

CHECK = {"op": "check", "channel": "software"}


def install(offer):
    return {"op": "install", "channel": "software", "confirmed": True, "offer": offer}


@pytest.fixture
def update(tmp_path, monkeypatch, github_record):
    root = tmp_path / ("AutoSali-" + local.VERSION)
    root.mkdir()
    old = {**release(local.VERSION), SOURCE: b"1" * 40 + b"\n", "docs/old.md": b"old"}
    write_files(root, {**old, SUMS: manifest(old)})
    (root / "personal.conf").write_bytes(b"private")
    home = local.private(tmp_path / "home")
    (home / "settings").write_bytes(b"private")
    remote = tmp_path / "repo"
    remote.mkdir()
    new = {**release("0.6.99"), "docs/new.md": b"new"}
    write_files(remote, new)

    def git(*args):
        return subprocess.run(
            ["git", "-c", "user.name=test", "-c", "user.email=test@localhost", *args],
            cwd=remote,
            capture_output=True,
            check=True,
        ).stdout

    git("init", "-b", "main")
    git("config", "uploadpack.allowFilter", "true")
    git("config", "uploadpack.allowAnySHA1InWant", "true")
    git("add", ".")
    git("commit", "-m", "本地测试")
    commit = git("rev-parse", "HEAD")
    raw = package("AutoSali-0.6.99", {**new, SOURCE: commit})
    tag = {
        "schema": "autosali.release.v1",
        "version": "0.6.99",
        "commit": commit.decode().strip(),
        "bytes": len(raw),
        "sha256": sha(raw),
    }
    git("tag", "-a", "v0.6.99", "-m", json.dumps(tag))
    github_record(remote)
    monkeypatch.setitem(delivery.REMOTE, "software", remote.as_uri())
    monkeypatch.setattr(manager, "prepare_release", lambda *a: None)
    backups, waits, steps = [], [], []
    monkeypatch.setattr(manager, "snapshot", lambda d: backups.append(d) or Path("test.dump"))
    monkeypatch.setattr(reads, "time", SimpleNamespace(monotonic=lambda: 0, sleep=waits.append))
    return SimpleNamespace(
        app=Manager(home, root, steps.append),
        git=git,
        old=old,
        new=new,
        raw=raw,
        tag=tag,
        backups=backups,
        waits=waits,
        steps=steps,
        target=tmp_path / "AutoSali-0.6.99",
    )


def trace_git(monkeypatch, before):
    original = subprocess.run

    def observe(args, **kwargs):
        if args[0] == "git" and "core.hooksPath=/dev/null" in args:
            before(args, kwargs)
        return original(args, **kwargs)

    monkeypatch.setattr(delivery.subprocess, "run", observe)


def test_only_changed_objects_requested_and_removed_files_absent(update, monkeypatch):
    app = update.app
    prior = inventory(app.root)
    _, offer = app.execute(CHECK)
    summary = app.report()["softwareSummary"]
    changed = {name: data for name, data in update.new.items() if update.old.get(name) != data}
    assert "新增 1、修改 2、移除 1" in summary
    assert f"{sum(map(len, changed.values())):,} 字节" in summary
    requests = []
    reused = []
    copy = manager.reuse_file

    def observe(args, kw):
        if "fetch" in args:
            requests.append(args[args.index("origin") + 1 :])
            assert "--filter=blob:none" in args or "--no-write-fetch-head" in args
        if "ls-tree" in args:
            assert "-l" not in args

    def reuse(src, dest, data):
        reused.append(str(src.relative_to(app.root)))
        copy(src, dest, data)

    trace_git(monkeypatch, observe)
    monkeypatch.setattr(manager, "reuse_file", reuse)
    app.execute(install(offer))
    assert requests == [
        ["refs/heads/main", "refs/tags/v0.6.99:refs/tags/v0.6.99"],
        sorted(map(blob_id, changed.values())),
    ]
    assert set(reused) == update.new.keys() - changed.keys()
    _, files = checked_files(update.target)
    assert package("AutoSali-0.6.99", files) == update.raw
    assert not (update.target / "docs/old.md").exists()
    assert not (update.target / "personal.conf").exists()
    assert (app.root / "personal.conf").read_bytes() == (app.home / "settings").read_bytes()
    assert len(update.backups) == 1 and app.state["previousSoftware"]["hash"] == prior
    for name in reused:
        assert not os.path.samefile(app.root / name, update.target / name)
    (update.target / "start.command").write_bytes(b"changed")
    assert inventory(app.root) == prior
    with pytest.raises(Rejected, match="已安装"):
        app.execute(install(offer))
    assert len(requests) == 2 and len(update.backups) == 1


@pytest.mark.parametrize("failure", ["content", "link", "listing", "registered"])
def test_invalid_baseline_never_reused_or_registered_for_rollback(update, monkeypatch, failure):
    app = update.app
    path = app.root / "start.command"
    if failure == "link":
        copy = app.home / "link-target"
        path.rename(copy)
        path.symlink_to(copy)
    elif failure == "listing":
        (app.root / SUMS).write_bytes(b"truncated")
    elif failure == "registered":
        app.state["installed"] = {"version": local.VERSION, "path": str(app.root), "hash": "f" * 64}
    else:
        path.write_bytes(b"bad")
    _, offer = app.execute(CHECK)
    assert "完整下载" in app.report()["softwareSummary"]
    monkeypatch.setattr(manager, "reuse_file", lambda *a: pytest.fail("复用了异常文件"))
    app.execute(install(offer))
    assert app.state["previousSoftware"] is None
    assert package("AutoSali-0.6.99", checked_files(update.target)[1]) == update.raw
    if failure == "content":
        assert path.read_bytes() == b"bad"


def test_changed_after_check_or_newer_check_needs_reconfirmation(update, monkeypatch):
    app = update.app
    _, offer = app.execute(CHECK)
    monkeypatch.setattr(manager, "fetch", lambda *a, **kw: pytest.fail("不应发起读取"))
    (app.root / "api.command").write_bytes(b"modified")
    with pytest.raises(Rejected, match="旧版文件已变化"):
        app.execute(install(offer))
    app.state["softwareOffer"] = {**offer, "digest": "0" * 64}
    with pytest.raises(Rejected, match="重新检查"):
        app.execute(install(offer))
    assert not update.backups and not update.target.exists()


def test_only_capability_error_falls_back_to_fresh_complete_download(update, monkeypatch):
    app = update.app
    _, offer = app.execute(CHECK)
    roots = []

    def observe(args, kw):
        if "fetch" in args:
            roots.append(kw["cwd"])
        if "--no-write-fetch-head" in args:
            raise subprocess.CalledProcessError(128, args, stderr=b"unadvertised object")

    trace_git(monkeypatch, observe)
    app.execute(install(offer))
    first, chunk, fallback = roots
    assert first == chunk and first != fallback
    assert package("AutoSali-0.6.99", checked_files(update.target)[1]) == update.raw
    assert not update.waits and len(update.backups) == 1
    assert any("完整读取" in step for step in update.steps)


@pytest.mark.parametrize("stage", ["tag", "download", "main"])
def test_once_interrupted_reads_reverify_release_and_activate_once(update, monkeypatch, stage):
    calls = []

    def observe(args, kw):
        if "fetch" in args:
            action = "main" if "refs/heads/main" in args else "tag"
            if "--no-write-fetch-head" in args:
                action = "download"
            if action == stage and action not in calls:
                calls.append(action)
                raise subprocess.CalledProcessError(128, args, stderr=b"RPC failed; curl 16")
            calls.append(action)
        if "ls-remote" in args:
            calls.append("check-tag")

    trace_git(monkeypatch, observe)
    _, offer = update.app.execute(CHECK)
    update.app.execute(install(offer))
    assert update.waits == [0.5] and calls.count("check-tag") == 1
    assert len(update.backups) == 1 and update.target.is_dir()


def test_tag_change_during_retry_aborts_before_backup(update, monkeypatch):
    _, offer = update.app.execute(CHECK)

    def change(args, kw):
        if "--no-write-fetch-head" in args and not update.waits:
            update.git("tag", "-fa", "v0.6.99", "-m", json.dumps({**update.tag, "bytes": 7}))
            raise subprocess.CalledProcessError(128, args, stderr=b"fatal: early EOF")

    trace_git(monkeypatch, change)
    with pytest.raises(Rejected, match="重新检查"):
        update.app.execute(install(offer))
    assert update.waits == [0.5] and not update.backups and not update.target.exists()


@pytest.mark.parametrize(
    "detail,retry,pattern",
    [
        (b"SSL_ERROR_SYSCALL", True, "网络"),
        (b"curl 92 HTTP/2 stream cancelled", True, "网络"),
        (b"fatal: Authentication failed", False, "授权"),
        (b"SSL certificate problem", False, "证书"),
        (b"error: 429", False, "配额"),
    ],
)
def test_retry_button_only_after_exhausted_transport(update, monkeypatch, detail, retry, pattern):
    app = update.app
    _, offer = app.execute(CHECK)
    replies, requests = [], []

    def fail(args, kw):
        if "fetch" in args:
            requests.append(args)
        if "--no-write-fetch-head" in args:
            raise subprocess.CalledProcessError(128, args, stderr=detail + b" secret-input")

    trace_git(monkeypatch, fail)
    monkeypatch.setattr(entry, "directory", lambda: app.home)
    monkeypatch.setattr(entry, "emit", lambda **kw: replies.append(kw))
    monkeypatch.chdir(app.root)
    assert entry.perform(install(offer)) == 1
    assert replies[-1]["retryable"] is retry and pattern in replies[-1]["message"]
    assert len(requests) == (4 if retry else 2)
    assert "secret-input" not in str(replies) + app.index.read_text()
    assert not update.backups and not update.target.exists()


@pytest.mark.parametrize("status", [403, 429])
def test_quota_must_not_trigger_cli(status, monkeypatch):
    response = httpx.Response(status, headers={"X-RateLimit-Remaining": "0"})
    monkeypatch.setattr(delivery.httpx, "stream", lambda *a, **kw: nullcontext(response))
    monkeypatch.setattr(delivery.github_cli, "executable", lambda: pytest.fail("不应切换授权"))
    with pytest.raises(Rejected, match="配额"):
        delivery.github_main("software")


def test_overlapping_request_cannot_overwrite_state(update, monkeypatch):
    app = update.app
    _, offer = app.execute(CHECK)
    before = app.index.read_bytes()
    monkeypatch.setattr(entry, "directory", lambda: app.home)
    with local.exclusive(app.home, "update.lock"), pytest.raises(Rejected, match="已有"):
        entry.perform(install(offer))
    assert app.index.read_bytes() == before and not update.backups


def test_damaged_staged_copy_preserves_prior_and_no_partial_activation(update, monkeypatch):
    app = update.app
    _, offer = app.execute(CHECK)
    before = app.index.read_bytes()
    monkeypatch.setattr(manager, "reuse_file", lambda src, dest, data: dest.write_bytes(b"bad"))
    with pytest.raises(Rejected):
        app.execute(install(offer))
    assert before == app.index.read_bytes() and inventory(app.root) == app.state["softwareBase"]
    assert not update.target.exists() and not list(app.root.parent.glob(".AutoSali-*"))


@pytest.mark.parametrize("failure", ["timeout", "tamper"])
def test_failed_preflight_preserves_active_version_and_backup(update, monkeypatch, failure):
    app = update.app
    _, offer = app.execute(CHECK)
    before = app.index.read_bytes()

    def prepare(target, release, progress, baseline):
        assert baseline == inventory(app.root)
        assert target == update.target and release == "0.6.99" and target.exists()
        assert "installed" not in Manager(app.home, app.root).state
        (target / ".venv").mkdir()
        if failure == "timeout":
            raise Rejected("准备超时")
        (target / "api.command").write_bytes(b"tampered")

    monkeypatch.setattr(manager, "prepare_release", prepare)
    with pytest.raises(Rejected, match="超时|发生变化"):
        app.execute(install(offer))
    assert len(update.backups) == 1 and app.index.read_bytes() == before
    assert not update.target.exists() and not list(app.root.parent.glob(".AutoSali-*"))
    assert inventory(app.root) == app.state["softwareBase"]
