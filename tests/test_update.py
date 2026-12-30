"""离线更新测试。使用临时 Git 和真实私有数据库，严禁启动包内脚本。"""

import io
import json
import plistlib
import shutil
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZipFile, ZipInfo

import pytest

from autosali import local
from autosali.settings import Rejected
from autosali.updates import delivery, manager
from autosali.updates.archive import write
from autosali.updates.inference import FEATURES
from autosali.updates.manager import Manager, inventory
from autosali.updates.payload import PIN, model, sha, software, version

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "macos/Sources/AutoSaliCore/Resources"


def release(tag):
    files = {
        name: (ROOT / name).read_bytes()
        for name in [
            "scripts/mac.sh",
            "api.command",
            "update.command",
            "macos/Package.swift",
            "uv.lock",
            "src/autosali/local.py",
        ]
    }
    files["start.command"] = b"exit 99"
    files["pyproject.toml"] = (
        (ROOT / "pyproject.toml").read_text().replace(local.VERSION, tag).encode()
    )
    files["macos/Scripts/Info.plist"] = (
        (ROOT / "macos/Scripts/Info.plist").read_text().replace(local.VERSION, tag).encode()
    )
    for path in (ROOT / "src/autosali/sql").glob("*.sql"):
        files[path.relative_to(ROOT).as_posix()] = path.read_bytes()
    return files


def candidate(tmp_path, tag="0.6.99", change=None):
    files = {**release(tag), "SOURCE_COMMIT.txt": b"1" * 40 + b"\n"}
    if change:
        change(files)
    return write(tmp_path, "AutoSali-" + tag, files)


def installed(tmp_path):
    root = tmp_path / ("AutoSali-" + local.VERSION)
    with ZipFile(candidate(tmp_path, local.VERSION)) as z:
        z.extractall(tmp_path)
    return root


def test_repository_versions_agree():
    info = plistlib.loads((ROOT / "macos/Scripts/Info.plist").read_bytes())
    assert info["CFBundleShortVersionString"] == local.VERSION
    assert info["CFBundleDisplayName"] == "AutoSali"
    assert version("1.10") > version("1.9.9")


def publish_tag(remote, folder, number="0.6.99", **changes):
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=remote)
    raw = write(
        folder, "AutoSali-" + number, {**release(number), "SOURCE_COMMIT.txt": revision}
    ).read_bytes()
    index = {
        "schema": "autosali.release.v1",
        "version": number,
        "commit": revision.decode().strip(),
        "bytes": len(raw),
        "sha256": sha(raw),
        **changes,
    }
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=test",
            "-c",
            "user.email=fixture@example.invalid",
            "tag",
            "-a",
            "v" + number,
            "-m",
            json.dumps(index),
        ],
        cwd=remote,
        check=True,
    )
    return raw


def test_no_checkout_git_update_and_offline(tmp_path, monkeypatch, github_record):
    remote = tmp_path / "模拟 远端"
    remote.mkdir()
    manager.write_files(remote, release("0.6.99"))

    def git(*args):
        return subprocess.run(["git", *args], cwd=remote, capture_output=True, check=True)

    git("init", "-b", delivery.BRANCH["software"])
    git("add", ".")
    git("-c", "user.name=fixture", "-c", "user.email=test@example.invalid", "commit", "-m", "test")
    monkeypatch.setitem(delivery.REMOTE, "software", remote.as_uri())
    github_record(remote)
    with pytest.raises(Rejected, match="发布摘要"):
        delivery.fetch("software")
    published = publish_tag(remote, tmp_path / "trusted")
    offer = delivery.fetch("software")
    assert offer["version"] == "0.6.99"
    data = delivery.fetch("software", offer)
    assert data == published and sha(data) == offer["digest"] and len(data) == offer["bytes"]
    assert software(data, sha(data), local.VERSION)[0] == "0.6.99"
    with pytest.raises(Rejected, match="远程版本"):
        delivery.fetch("software", {**offer, "commit": "0" * 40})
    with pytest.raises(Rejected, match="远程版本"):
        delivery.fetch("software", {**offer, "digest": "0" * 64})
    git(
        "-c",
        "user.name=test",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "--allow-empty",
        "-m",
        "moved",
    )
    with pytest.raises(Rejected, match="发布摘要"):
        delivery.fetch("software", offer)
    monkeypatch.setitem(delivery.REMOTE, "software", (tmp_path / "no-repo").as_uri())
    with pytest.raises(Rejected, match="网络"):
        delivery.fetch("software")


def test_conflicting_archive_and_integrity(tmp_path):
    data = candidate(tmp_path).read_bytes()
    with pytest.raises(Rejected, match="不一致"):
        software(data + b"broken", sha(data), local.VERSION)
    with pytest.raises(Rejected, match="相同"):
        software(data, sha(data), "0.7.0")
    raw = io.BytesIO()
    with ZipFile(raw, "w") as z:
        z.writestr("../start.command", b"bad")
    with pytest.raises(Rejected):
        software(raw.getvalue(), sha(raw.getvalue()), local.VERSION)

    def tamper(files):
        files["src/autosali/sql/001_market.sql"] = b"bad"

    broken = candidate(tmp_path / "sql", change=tamper).read_bytes()
    with pytest.raises(Rejected, match="数据库"):
        software(broken, sha(broken), local.VERSION)


@pytest.mark.parametrize("via_git", [False, True])
def test_software_recovery(tmp_path, monkeypatch, github_record, via_git):
    monkeypatch.setattr(manager, "prepare_release", lambda *a: None)  # 夹具不含原生构建入口
    if not shutil.which("python"):
        pytest.skip("未安装 Python")
    pytest.importorskip("pgserver")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="install-") as path:
        home = Path(path)
        with local.cluster(home):
            pass
        root = installed(tmp_path)
        old_hash = inventory(root)
        agent = Manager(home, root)
        target = tmp_path / "AutoSali-0.6.99"
        action = {"op": "install", "channel": "software", "confirmed": True}
        remote = tmp_path / "AutoSali"
        remote.mkdir()
        manager.write_files(remote, release("0.6.99"))
        for args in (["init", "-b", "main"], ["add", "."], ["commit", "-m", "candidate"]):
            subprocess.run(
                ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", *args],
                cwd=remote,
                check=True,
                capture_output=True,
            )
        monkeypatch.setitem(delivery.REMOTE, "software", remote.as_uri())
        github_record(remote)
        expected = publish_tag(remote, tmp_path / "trusted")
        _, offer = agent.execute({"op": "check", "channel": "software"})
        assert offer["digest"] == sha(expected)
        if via_git:
            action.update(offer=offer)
            with pytest.raises(Rejected, match="摘要"):
                agent.execute({**action, "offer": {**offer, "digest": None}})
            with pytest.raises(Rejected, match="远程版本"):
                agent.execute({**action, "offer": {**offer, "digest": "a" * 64}})
        else:
            monkeypatch.setitem(delivery.REMOTE, "software", (tmp_path / "unavailable").as_uri())
            agent = Manager(home, root)
            action.update(file=str(tmp_path / "trusted/AutoSali-0.6.99.zip"))
            with pytest.raises(Rejected, match="摘要"):
                agent.execute({**action, "file": str(candidate(tmp_path))})
        with pytest.raises(Rejected, match="确认"):
            agent.execute({**action, "confirmed": False})
        with pytest.raises(Rejected, match="摘要"):
            agent.execute({**action, "digest": "a" * 64})
        assert not target.exists() and inventory(root) == old_hash
        with monkeypatch.context() as context:

            def failure(*args, **kwargs):
                raise OSError("test")

            context.setattr(agent, "commit", failure)
            with pytest.raises(OSError):
                agent.execute(action)
            assert not target.exists() and inventory(root) == old_hash
        agent.execute(action)
        assert target.exists() and inventory(root) == old_hash
        assert Manager(home, root).report()["installed"] == "0.6.99"
        if via_git:
            assert (target / "SOURCE_COMMIT.txt").read_text().strip() == offer["commit"]
        assert len(list((home / "backups").glob("*.dump"))) == 2
        assert not list(tmp_path.glob(".AutoSali-*"))
        with pytest.raises(Rejected):
            agent.execute(action)
        with pytest.raises(Rejected):
            agent.execute({"channel": "software", "op": "revert"})
        before = agent.report()["previousSoftware"]
        assert before == local.VERSION
        agent.execute({"channel": "software", "op": "revert", "confirmed": True})
        assert agent.report()["installed"] == local.VERSION
        assert inventory(root) == old_hash


def encoding(data):
    return json.dumps(data, allow_nan=False).encode()


def fixture(tag="1.0", patch=None, *, intercept=0):
    # 仅用于格式和负路径测试。两天等价输入的常数预测，无真实训练数据或发布权重。
    meta = {
        "name": "ProvMO",
        "product": "AutoSali",
        "version": tag,
        "algorithm": "pooled_binary_logistic_l2",
        "part": "holdout24",
        "schema": "autosali.offline.probability.v1",
        "scope": "offline_history_only",
        "features": FEATURES,
        "signature": {
            "input": [
                "symbol",
                "t_utc_ms",
                "status",
                "25 positive hourly close prices from t-26h to t-2h",
            ],
            "labels": ["symbol", "t_utc_ms", "status", "open at t", "close at t+23h"],
            "label": "price at t+24h strictly above opening at t",
            "output": {"probability_up_24h": "float in [0,1] or null"},
        },
        "frozen_at_utc": "2024-09-03T00:00:00Z",
        "dependencies": ["Python standard library"],
        "compatible": {
            "format": "json",
            "adapter": "research-only",
            "min_reader": "1.0.0",
            "before_reader": "2.0.0",
            "min_python": "3.10",
        },
        "lineage": {
            "repository": "provestx/ProvMO",
            "source": "OKX public 1H history-candles",
            "source_commit": "5" * 40,
            "sources_sha256": "6" * 64,
            "training_commit": "0" * 40,
            "evaluation_commit": "1" * 40,
            "snapshot_sha256": "2" * 64,
            "training_inputs_sha256": "3" * 64,
            "training_targets_sha256": "4" * 64,
        },
        "evaluation": {
            part: {
                "usable": 2,
                "planned": 2,
                "from_utc": "2024-09-01T00:00:00Z",
                "until_utc": "2024-09-03T00:00:00Z",
                "auc": 0.5,
                "error_rate": 0.5,
                "brier": 0.25,
                "reference_brier": 0.25,
            }
            for part in ["fit24", "validation24", "holdout24", "forward26"]
        },
    }
    weights = {
        "name": meta["name"],
        "version": tag,
        "kind": meta["algorithm"],
        "purpose": meta["scope"],
        "features": FEATURES,
        "center": [0] * 6,
        "weights": [0] * 6,
        "scale": [1] * 6,
        "intercept": intercept,
        "clip": 6,
        "input": "25 positive consecutive hourly closes t-26h to t-2h",
        "output": "probability_up_24h",
        "target": "close[t+23h] > open[t]",
        "fit": {
            "rows": 2,
            "positives": 1,
            "first": 0,
            "stop": 1,
            "x_sha256": "3" * 64,
            "y_sha256": "4" * 64,
            "steps": 1,
            "penalize_intercept": False,
            "initial": "zero",
            "step_size": 1,
            "l2": 0,
            "base_rate": 0.5,
            "initial_log_loss": 0.693147,
            "final_log_loss": 0.693147,
        },
    }
    score = {
        "n": 2,
        "brier": 0.25,
        "auc": 0.5,
        "error_count": 1,
        "error_rate": 0.5,
        "log_loss": 0.693147,
    }
    report = {
        "part": meta["part"],
        "planned": 2,
        "eligible": 2,
        "positive": 1,
        "ties": 0,
        "candidate": score,
        "training_rate": score,
        "omit_block_min": 0,
        "omit_block_max": 0,
        "blocks": [{"index": 0, "n": 2, "brier_diff": 0}],
        "calibration": [{"bin": 0, "n": 2, "mean": 0.5, "frequency": 0.5}],
    }
    first, day = 1725148800000, 86400000
    panel = {
        "part": meta["part"],
        "first": first,
        "start": first - 2 * day,
        "stop": first + 2 * day,
    }
    rows = [["TEST-USDT-SWAP", first + i * day, "ok"] for i in range(2)]
    files = {
        "model.json": encoding(weights),
        "evaluation.json": encoding(report),
        "inputs.json": encoding({**panel, "rows": [row + [1] * 25 for row in rows]}),
        "targets.json": encoding({**panel, "rows": [rows[0] + [1, 2], rows[1] + [2, 1]]}),
    }
    meta["files"] = {name: {"sha256": sha(raw), "bytes": len(raw)} for name, raw in files.items()}
    if patch:
        patch(meta)
    files["manifest.json"] = encoding(meta)
    raw = io.BytesIO()
    with ZipFile(raw, "w") as z:
        for key, data in files.items():
            # 同一份夹具会跨请求重建。固定归档时间，避免把时间变化误认为换包。
            z.writestr(ZipInfo(key, date_time=(2024, 9, 3, 0, 0, 0)), data)
    return raw.getvalue()


def test_model_trust_compatibility_and_independent_revert(tmp_path):
    ctx = Manager(tmp_path, ROOT)
    initial = fixture()
    with pytest.raises(Rejected):
        model(initial, PIN)
    fake = fixture("0.1")
    with pytest.raises(Rejected, match="同名"):
        model(fake, sha(fake))
    incompatible = fixture(patch=lambda v: v["compatible"].update(min_reader="3.0.0"))
    with pytest.raises(Rejected, match="不兼容"):
        model(incompatible, sha(incompatible))
    bad = fixture(patch=lambda v: v["files"]["model.json"].update(bytes=7))
    with pytest.raises(Rejected, match="内部文件"):
        model(bad, sha(bad))
    ctx.import_model(initial, sha(initial))
    another = fixture("1.1")
    ctx.import_model(another, sha(another))
    assert ctx.report()["model"]["model"]["version"] == "1.1"
    ctx.revert_model()
    info = ctx.report()
    assert info["model"]["model"]["version"] == "1.0"
    assert info["previousModel"]["model"]["version"] == "1.1"
    Path(info["modelPath"]).write_text("{}")
    assert ctx.report()["damaged"] and "model" not in ctx.report()
    ctx.revert_model()
    assert ctx.report()["model"]["model"]["version"] == "1.1"
    assert not (tmp_path / "pg16").exists()


def test_release_has_no_embedded_model():
    assert sorted(p.name for p in RES.iterdir() if p.is_file()) == ["AutoSali.png", "review.json"]
    assert (RES / "AutoSali.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert not (ROOT / "research").exists()
    assert delivery.REMOTE == {
        "software": "https://github.com/provestx/AutoSali.git",
        "model": "https://github.com/provestx/ProvMO.git",
    }
    assert set(delivery.BRANCH.values()) == {"main"}


def test_failed_model_install_preserves_previous_and_can_repair(tmp_path, monkeypatch):
    ctx = Manager(tmp_path, ROOT)
    initial, upgrade = fixture(), fixture("1.1")
    ctx.import_model(initial, sha(initial))
    old = ctx.report()["model"]
    wrong_scores = fixture("1.1", intercept=1)
    with pytest.raises(Rejected, match="复算"):
        ctx.import_model(wrong_scores, sha(wrong_scores))
    with pytest.raises(Rejected, match="相同"):
        ctx.import_model(initial, sha(initial))
    with monkeypatch.context() as patch:

        def fail(*args, **kw):
            raise OSError("state write failed")

        patch.setattr(ctx, "commit", fail)
        with pytest.raises(OSError):
            ctx.import_model(upgrade, sha(upgrade))
        assert not (ctx.space / "models" / sha(upgrade)).exists()
    assert Manager(tmp_path, ROOT).report()["model"] == old
    ctx.import_model(upgrade, sha(upgrade))
    Path(ctx.report()["modelPath"]).write_bytes(b"damaged")
    ctx.import_model(upgrade, sha(upgrade))
    assert "damaged" not in ctx.report()
    ctx.revert_model()
    assert ctx.report()["model"] == old


def test_model_git_channel_and_offline_restart(tmp_path, monkeypatch, github_record):
    remote = tmp_path / "model"
    remote.mkdir()
    clean = tmp_path / "home"
    clean.mkdir()
    ctx = Manager(clean, ROOT)
    raw = fixture()
    with ZipFile(io.BytesIO(raw)) as z:
        stamp = {
            "schema": "provmo.release.v1",
            "bytes": len(raw),
            "version": "1.0",
            "sha256": sha(raw),
            "model_sha256": sha(z.read("model.json")),
            "manifest_sha256": sha(z.read("manifest.json")),
        }
    manager.write_files(
        remote, {"releases/ProvMO-1.0.zip": raw, "releases/current.json": encoding(stamp)}
    )

    def git(*args):
        subprocess.run(
            ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", *args],
            cwd=remote,
            capture_output=True,
            check=True,
        )

    git("init", "-b", "main")
    git("add", ".")
    git("commit", "-m", "release")
    monkeypatch.setitem(delivery.REMOTE, "model", remote.as_uri())
    github_record(remote)
    _, offer = ctx.execute({"op": "check", "channel": "model"})
    assert offer["digest"] == sha(raw) and offer["bytes"] == len(raw)
    action = {
        "op": "install",
        "channel": "model",
        "confirmed": True,
        "offer": offer,
    }
    with pytest.raises(Rejected, match="确认"):
        ctx.execute({**action, "confirmed": False})
    with pytest.raises(Rejected, match="远程版本"):
        ctx.execute({**action, "offer": {**offer, "digest": "5" * 64}})
    assert "model" not in ctx.report()
    with pytest.raises(Rejected, match="版本、清单"):
        model(raw, sha(raw), offer={**offer, "manifestSha256": "5" * 64})
    ctx.execute(action)
    (remote / "releases/current.json").write_bytes(encoding({**stamp, "sha256": "f" * 64}))
    git("commit", "-am", "moved")
    with pytest.raises(Rejected, match="远程版本"):
        ctx.execute(action)
    changed = delivery.fetch("model")
    with pytest.raises(Rejected, match="索引"):
        delivery.fetch("model", changed)
    monkeypatch.setitem(delivery.REMOTE, "model", (remote / "unavailable").as_uri())
    with pytest.raises(Rejected, match="网络"):
        ctx.execute({"channel": "model", "op": "check"})
    offline = Manager(clean, ROOT)
    assert offline.report(sample="TEST-USDT-SWAP@2024-09-02")["model"]["replay"] == {
        "count": 2,
        "sampleId": "TEST-USDT-SWAP@2024-09-02",
        "probability": 0.5,
        "brier": 0.25,
        "referenceBrier": 0.25,
        "up": False,
    }
    with pytest.raises(Rejected, match="样本"):
        offline.report(sample="TEST-USDT-SWAP@2030-01-01")
    offline.revert_model()
    assert "model" not in offline.report()
    offline_action = {
        "file": str(remote / "releases/ProvMO-1.0.zip"),
        "channel": "model",
        "op": "install",
        "confirmed": True,
    }
    with pytest.raises(Rejected, match="发布摘要"):
        Manager(tmp_path, ROOT).execute(offline_action)
    with pytest.raises(Rejected, match="一种"):
        offline.execute({**offline_action, "offer": offer})
    offline.execute(offline_action)
    assert offline.report()["model"]["digest"] == sha(raw)
    offline.revert_model()
    offline.revert_model()
    assert offline.report()["model"]["digest"] == sha(raw)


@pytest.mark.parametrize(
    "invalid",
    [
        {"schema": "provmo.release.v2"},
        {"version": "../bad"},
        {"sha256": "abc"},
        {"bytes": True},
        {"bytes": 2**30},
        {"url": "https://example.invalid"},
    ],
)
def test_bad_index_rejected(invalid):
    fields = {
        "schema": "provmo.release.v1",
        "version": "1.0",
        "bytes": 1,
        "sha256": "1" * 64,
        "model_sha256": "2" * 64,
        "manifest_sha256": "3" * 64,
    }
    with pytest.raises(Rejected):
        delivery.release_index(encoding({**fields, **invalid}))


@pytest.mark.parametrize(
    "field,value",
    [
        ("author", {"id": -1}),
        ("committer", {"id": -1}),
        ("sha", "b" * 40),
        ("tree", {"sha": "a" * 40}),
        ("verification", {"verified": False, "reason": "invalid"}),
        ("verification", {"verified": True, "reason": "unknown_key"}),
        ("verification", {}),
    ],
)
def test_verified_github_release_only(field, value, monkeypatch):
    record = {
        "sha": "a" * 40,
        "author": {"id": 306046961},
        "committer": {"id": 19864447},
        "commit": {
            "tree": {"sha": "b" * 40},
            "verification": {"verified": True, "reason": "valid"},
        },
    }
    (record if field in record else record["commit"])[field] = value
    monkeypatch.setattr(delivery, "github_main", lambda _, reads=None: record)
    with pytest.raises(Rejected, match="签名"):
        delivery.verify_main("model", "a" * 40, "b" * 40)


@pytest.mark.parametrize(
    "change",
    [
        {"sha256": "0" * 64},
        {"bytes": 1},
        {"version": "0.7.0"},
        {"bytes": True},
        {"url": "untrusted"},
    ],
)
def test_software_tag_refuses_modified_update(tmp_path, monkeypatch, github_record, change):
    remote = tmp_path / "remote"
    remote.mkdir()
    manager.write_files(remote, release("0.6.99"))
    for step in (["init", "-b", "main"], ["add", "."], ["commit", "-m", "test"]):
        subprocess.run(
            ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", *step],
            cwd=remote,
            capture_output=True,
            check=True,
        )
    monkeypatch.setitem(delivery.REMOTE, "software", remote.as_uri())
    github_record(remote)
    publish_tag(remote, tmp_path / "published", **change)
    agent = Manager(tmp_path, installed(tmp_path))
    with pytest.raises(Rejected, match="发布摘要"):
        _, offer = agent.execute({"op": "check", "channel": "software"})
        agent.execute({"op": "install", "channel": "software", "confirmed": True, "offer": offer})
    assert not (tmp_path / "AutoSali-0.6.99").exists() and not (tmp_path / "pg16").exists()


def test_rollback_checks_session_and_selected_reader(monkeypatch):
    from autosali.control import demo

    agent = object.__new__(Manager)
    agent.state = {}
    monkeypatch.setattr(demo, "_pending", lambda db: {"state": {"finishing": True}})
    with pytest.raises(Rejected, match="未决"):
        agent._check_rollback(None, "0.6.8")
    monkeypatch.setattr(demo, "_pending", lambda db: None)
    for k in ("deployment", "nextDeployment"):
        agent.state = {k: {"schema": "provmo.simulation.bcd.index.v5"}}
        with pytest.raises(Rejected, match="已选部署"):
            agent._check_rollback(None, "0.6.7")
        agent._check_rollback(None, "0.6.8")
    agent.state = {"followDeployment": True}
    with pytest.raises(Rejected, match="接续"):
        agent._check_rollback(None, "0.6.7")


def test_install_guide_version_matches_package():
    guide = (ROOT / "README.md").read_text()
    assert "# AutoSali " + local.VERSION in guide
    assert "AutoSali-" + local.VERSION + ".zip" in guide
    assert "releases/tag/v" + local.VERSION in guide
    assert "目标为 " + local.VERSION in guide


def test_restore_dump_before_switch():
    """真实 pg_dump/pg_restore。固定新建本机临时库，不访问用户目录。"""
    from runpy import run_path

    import psycopg
    from psycopg.conninfo import make_conninfo

    from autosali.control.practice import initial
    from autosali.ledger.repository import Journal
    from autosali.store import database

    verify = run_path(str(ROOT / "scripts" / "verify_restore.py"))["verify"]
    pytest.importorskip("pgserver")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="restore-") as path:
        home = Path(path)
        with local.cluster(home) as dsn:
            with database(dsn) as db:
                Journal(db).create(initial())
            before = verify(dsn)
            assert before["离线账本数"] == 1 and not before["取得执行权"]
            dump = local.backup(home, dsn)
            with psycopg.connect(dsn, autocommit=True) as conn:
                conn.execute("CREATE DATABASE recovered_test")
            restored = make_conninfo(dsn, dbname="recovered_test")
            local.pg(
                "pg_restore",
                "--no-owner",
                "--no-acl",
                "--exit-on-error",
                "--dbname",
                restored,
                dump,
            )
            assert verify(restored) == before
