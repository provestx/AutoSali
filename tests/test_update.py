"""离线更新测试。使用临时 Git 和真实私有数据库，严禁启动包内脚本。"""

import io
import json
import plistlib
import shutil
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZipFile

import pytest

from autosali import local
from autosali.settings import Rejected
from autosali.updates import delivery, manager
from autosali.updates.archive import write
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


def candidate(tmp_path, tag="0.4.1", change=None):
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


def test_no_checkout_git_update_and_offline(tmp_path, monkeypatch):
    remote = tmp_path / "模拟 远端"
    remote.mkdir()
    manager.write_files(remote, release("0.4.1"))

    def git(*args):
        return subprocess.run(["git", *args], cwd=remote, capture_output=True, check=True)

    git("init", "-b", delivery.BRANCH["software"])
    git("add", ".")
    git("-c", "user.name=fixture", "-c", "user.email=test@example.invalid", "commit", "-m", "test")
    monkeypatch.setattr(delivery, "REMOTE", remote.as_uri())
    offer = delivery.fetch("software")
    assert offer["version"] == "0.4.1"
    data = delivery.fetch("software", offer)
    assert software(data, sha(data), local.VERSION)[0] == "0.4.1"
    with pytest.raises(Rejected, match="远程版本"):
        delivery.fetch("software", {**offer, "commit": "0" * 40})
    monkeypatch.setattr(delivery, "REMOTE", (tmp_path / "no-repo").as_uri())
    with pytest.raises(Rejected, match="网络"):
        delivery.fetch("software")


def test_conflicting_archive_and_integrity(tmp_path):
    data = candidate(tmp_path).read_bytes()
    with pytest.raises(Rejected, match="不一致"):
        software(data + b"broken", sha(data), local.VERSION)
    with pytest.raises(Rejected, match="相同"):
        software(data, sha(data), "0.5.1")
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


def test_software_recovery(tmp_path, monkeypatch):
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
        archive = candidate(tmp_path)
        target = tmp_path / "AutoSali-0.4.1"
        action = {
            "op": "install",
            "channel": "software",
            "file": str(archive),
            "digest": sha(archive.read_bytes()),
            "confirmed": True,
        }
        with monkeypatch.context() as context:

            def failure(*args, **kwargs):
                raise OSError("test")

            context.setattr(agent, "commit", failure)
            with pytest.raises(OSError):
                agent.execute(action)
            assert not target.exists() and inventory(root) == old_hash
        agent.execute(action)
        assert target.exists() and inventory(root) == old_hash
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


def fixture(tag="1.0", patch=None):
    # 仅测试读取器。其余数值来自已交付的真实摘要，不作为新模型发布。
    base = json.loads((RES / "ProvMO.json").read_bytes())
    meta, weights, report = (base[k] for k in ("manifest", "model", "evaluation"))
    weights["version"] = meta["version"] = tag
    files = {"model.json": encoding(weights), "evaluation.json": encoding(report)}
    for name, count in [("inputs", 25), ("targets", 2)]:
        rows = [
            ["TEST", n, "ok", *([1] * count)] if n < 2800 else ["TEST", n, "missing"]
            for n in range(3000)
        ]
        files[name + ".json"] = encoding({"part": meta["part"], "rows": rows})
    meta["files"] = {name: {"sha256": sha(raw), "bytes": len(raw)} for name, raw in files.items()}
    if patch:
        patch(meta)
    files["manifest.json"] = encoding(meta)
    raw = io.BytesIO()
    with ZipFile(raw, "w") as z:
        for key, data in files.items():
            z.writestr(key, data)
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


def test_preview_is_real():
    preview = json.loads((RES / "ProvMO.json").read_bytes())
    raw = (RES / "ProvMO-0.1.model.json").read_bytes()
    assert preview["digest"] == PIN and json.loads(raw) == preview["model"]
    assert sha(raw) == preview["manifest"]["files"]["model.json"]["sha256"]
    assert len(preview["model"]["weights"]) == 6
    assert preview["evaluation"]["candidate"]["brier"] == 0.258810405625
