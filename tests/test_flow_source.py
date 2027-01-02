"""用合成 GitHub 响应覆盖正式解析器，不签发、不联网、不使用登录或账户。"""

from types import SimpleNamespace

import pytest

from autosali.abi import flow_source as flow
from autosali.settings import Rejected
from autosali.strategies.contract import encode
from autosali.updates import model_source
from autosali.updates.payload import sha


class Transport(model_source.ModelSource):
    """只替换 HTTP 层，保留身份、GitHub 验证结果、Git 树、blob 和 SHA 核对。"""

    def __init__(self):
        self.paths = []
        self.routes = {"": {"full_name": "provestx/ProvMO", "id": 1512912257, "private": True}}

    def _read(self, host, path, accept, limit, **options):
        assert host == model_source.API and not any(options.values())
        self.paths.append(path)
        value = self.routes[path]
        if accept == model_source.JSON:
            value = encode(value)
        else:
            assert accept == model_source.RAW
        assert type(value) is bytes and len(value) <= limit
        return value

    def blob(self, name, raw, mode="100644"):
        oid = model_source._oid("blob", raw)
        self.routes["/git/blobs/" + oid] = raw
        return {"path": name, "type": "blob", "mode": mode, "sha": oid, "size": len(raw)}

    def tree(self, name, entries):
        items = sorted(entries, key=lambda e: e["path"])
        raw = b"".join(
            (e["mode"].lstrip("0") + " " + e["path"] + "\0").encode() + bytes.fromhex(e["sha"])
            for e in items
        )
        oid = model_source._oid("tree", raw)
        self.routes["/git/trees/" + oid] = {"tree": items, "truncated": False, "sha": oid}
        return {"path": name, "mode": "040000", "type": "tree", "sha": oid}

    def release(self, version="0.2.2", *, current=True, history=None, revoked=(), fault=None):
        content = {name: encode({"name": name, "v": version}) for name in flow.ROLES}
        pins = {k: sha(v) for k, v in content.items()}
        blobs = [self.blob(pins[k] + ".bin", raw) for k, raw in content.items()]
        data = {
            "version": version,
            "schema": "autosali.demo-flow.v1",
            "scope": "okx-demo",
            "files": pins,
            "history": history or {},
            "revoked": list(revoked),
            "revision": 1,
            "validFromMs": 1796083200000,
        }
        if fault == "scope":
            data["scope"] = "live"
        elif fault == "extra-role":
            pins["strategy"] = sha(b"extra")
            blobs.append(self.blob(pins["strategy"] + ".bin", b"extra"))
        elif fault == "extra-file":
            blobs.append(self.blob("payload.py", b"never executed"))
        elif fault == "executable":
            blobs[0]["mode"] = "100755"
        elif fault == "link":
            blobs[0]["mode"] = "120000"
        elif fault == "oversized":
            blobs[0]["size"] = 2 * 1024**2 + 1
        elif fault == "missing":
            blobs.pop()
        elif fault == "mismatch":
            blobs[0] = self.blob(blobs[0]["path"], b"wrong binary")
        raw = encode(data)
        if fault == "newline":
            raw = raw[:-1]
        elif fault == "duplicate":
            raw = b'{"scope":"okx-demo",' + raw[1:]
        blobs.append(self.blob("manifest.json", raw))
        folder = self.tree("demo-flow-v1", blobs)
        root = self.tree("", [self.tree("releases", [folder])])
        digest = sha(raw)
        # 仅模拟 GitHub 对提交的响应，不生成、存储或宣称取得发行签名。
        commit = ("a" if current else "b") * 40
        record = {
            "sha": commit,
            "author": {"id": 306046961},
            "committer": {"id": 19864447},
            "commit": {
                "message": "demo\n\nAutoSali-Demo-SHA256: " + digest,
                "verification": {"verified": True, "reason": "valid"},
                "tree": {"sha": root["sha"]},
            },
        }
        if current:
            self.routes["/branches/main"] = {"name": "main", "commit": record}
        self.routes["/commits/" + commit + "?per_page=1"] = record
        return SimpleNamespace(
            raw=raw,
            record=record,
            digest=digest,
            commit=commit,
            content=content,
            pins=pins,
            tree=root["sha"],
            ref={version: {"commit": commit, "manifestSha256": digest}},
        )


@pytest.fixture
def repo(monkeypatch):
    feed = Transport()
    monkeypatch.setattr(flow, "_transport", lambda: feed)
    return feed


def test_signed_head_explicit_version_lazy_blobs_and_confirmation(repo):
    head = repo.release()
    origin = flow.source()
    assert origin.commit == head.commit and origin.manifest == origin.current_manifest == head.raw
    assert sum(x.startswith("/git/blobs/") for x in repo.paths) == 1
    assert flow.source("0.2.2").manifest == origin.manifest
    for role, pin in head.pins.items():
        assert origin.read(pin) == head.content[role]
    assert origin.confirm() is None
    n = len(repo.paths)
    for bad in ("../bin", None, 42, head.digest, "d" * 64):
        with pytest.raises(Rejected):
            origin.read(bad)
    assert len(repo.paths) == n
    assert not any(path.startswith("/releases") or "simulation" in path for path in repo.paths)


@pytest.mark.parametrize(
    "fault",
    [
        "scope",
        "extra-role",
        "extra-file",
        "executable",
        "link",
        "oversized",
        "missing",
        "newline",
        "duplicate",
    ],
)
def test_manifest_and_folder_bound_before_loading_data(repo, fault):
    repo.release(fault=fault)
    with pytest.raises(Rejected):
        flow.source()


@pytest.mark.parametrize(
    "fault",
    [
        "private",
        "owner",
        "web-flow",
        "verification",
        "missing",
        "repeat",
        "hash",
        "tree",
        "truncated",
    ],
)
def test_reject_untrusted_or_changed_commit(repo, fault):
    head = repo.release()
    record = head.record
    signed = record["commit"]
    if fault == "private":
        repo.routes[""]["private"] = False
    elif fault == "owner":
        record["author"]["id"] += 1
    elif fault == "web-flow":
        record["committer"]["id"] += 1
    elif fault == "verification":
        signed["verification"]["verified"] = False
    elif fault == "missing":
        signed["message"] = "no pin"
    elif fault == "repeat":
        signed["message"] += "\nAutoSali-Demo-SHA256: " + head.digest
    elif fault == "hash":
        signed["message"] = signed["message"].replace(head.digest, "c" * 64)
    elif fault == "tree":
        repo.routes["/git/trees/" + head.tree]["tree"][0]["sha"] = "d" * 40
    else:
        repo.routes["/git/trees/" + head.tree]["truncated"] = True
    with pytest.raises(Rejected):
        flow.source()


def test_check_both_blob_and_named_digest(repo):
    head = repo.release(fault="mismatch")
    with pytest.raises(Rejected):
        flow.source().read(head.pins["model"])
    head = repo.release()
    origin = flow.source()
    expected = head.content["model"]
    oid = model_source._oid("blob", expected)
    repo.routes["/git/blobs/" + oid] = b"x" * len(expected)
    with pytest.raises(Rejected):
        origin.read(head.pins["model"])


def test_only_explicit_signed_history_and_recheck_latest(repo):
    old = repo.release("0.2.1", current=False)
    repo.release()
    with pytest.raises(Rejected):
        flow.source("0.2.1")
    head = repo.release(history=old.ref)
    saved = flow.source("0.2.1")
    assert saved.manifest == old.raw and saved.commit == old.commit
    assert saved.current_manifest == head.raw
    assert saved.read(old.pins["weights"]) == old.content["weights"]
    assert saved.confirm() is None
    repo.release(history=old.ref, revoked=[old.commit])
    with pytest.raises(Rejected):
        saved.confirm()


@pytest.mark.parametrize(
    "fault",
    [
        "version",
        "commit",
        "manifest",
        "member",
        "operator",
        "unsigned",
        "different",
        "self-revoked",
    ],
)
def test_rollback_never_bypasses_active_revocations(repo, fault):
    old = repo.release("0.2.1", current=False, revoked=["0.2.1"] if fault == "self-revoked" else [])
    revoked = {
        "version": "0.2.1",
        "commit": old.commit,
        "manifest": old.digest,
        "member": old.pins["model"],
        "operator": next(iter(flow.OPERATORS.values())),
    }
    if fault == "unsigned":
        old.record["commit"]["verification"]["reason"] = "unsigned"
    elif fault == "different":
        old.ref["0.2.1"]["manifestSha256"] = "c" * 64
    repo.release(history=old.ref, revoked=[revoked[fault]] if fault in revoked else [])
    with pytest.raises(Rejected):
        flow.source("0.2.1")


def test_cli_uses_only_fixed_read_endpoint(monkeypatch):
    requests = []
    monkeypatch.setattr(flow.github_cli, "executable", lambda: "/usr/bin/gh")
    monkeypatch.setattr(flow.github_cli, "environment", lambda: {"GH_PROMPT_DISABLED": "1"})

    def call(cmd, **opts):
        requests.append((cmd, opts))
        return SimpleNamespace(stdout=b"{}")

    monkeypatch.setattr(flow.subprocess, "run", call)
    client = flow._CliSource()
    assert client._json("/branches/main") == {}
    cmd, opts = requests[0]
    assert cmd[-1] == "repos/provestx/ProvMO/branches/main"
    assert cmd[:6] == ["/usr/bin/gh", "api", "--hostname", "github.com", "--method", "GET"]
    assert opts["cwd"] == "/" and opts["env"] == {"GH_PROMPT_DISABLED": "1"}
    with pytest.raises(Rejected):
        client._read("other.example", "/branches/main", flow.JSON, 2048)
    assert len(requests) == 1


def test_rollback_is_signed_and_read_only(repo, tmp_path, monkeypatch):
    from autosali.abi import flow_install
    from autosali.control import flow_check

    old = repo.release("0.2.2", current=False)
    new = repo.release("0.2.3", history=old.ref)
    monkeypatch.setattr(flow_install, "directory", lambda: tmp_path / "Operators" / "x")
    with pytest.raises(Rejected):
        flow_install._installed_origin("before", "0.2.3")
    for release in (old, new):
        (tmp_path / "PairModels" / release.digest).mkdir(parents=True)
    assert flow_install._installed_origin("before", "0.2.3").manifest == old.raw
    assert flow_install._installed_origin("selected", "0.2.2").manifest == old.raw
    assert flow_check.valid_lookup("before", "0.2.3")
    assert not flow_check.valid_lookup("before", "../../data")
    repo.release("0.2.4", history=old.ref, revoked=[old.digest])
    with pytest.raises(Rejected):
        flow_install._installed_origin("before", "0.2.3")


def test_local_display_never_contacts_source_or_authorizes_install(tmp_path, monkeypatch):
    from autosali.abi import flow_install
    from autosali.control import flow_check

    operators = tmp_path / "Operators" / "x"
    operators.mkdir(parents=True, mode=0o700)
    for name in flow_install.demo_flow.OPERATORS:
        (operators / name).touch()
    monkeypatch.setattr(flow_install, "directory", lambda: operators)
    monkeypatch.setattr(flow, "source", lambda *args: pytest.fail("页面恢复不得联网"))
    for version in ("0.2.2", "0.2.10"):
        raw = encode({"version": version})
        folder = tmp_path / "PairModels" / sha(raw)
        folder.mkdir(parents=True, mode=0o700)
        (folder / "manifest.json").write_bytes(raw)
        (folder / "strategy.json").write_bytes(encode({"id": "demo", "version": "1.0.0"}))

    assert flow_check.valid_lookup("local", "")
    assert not flow_check.valid_lookup("local", "../escape")
    assert flow_install.check(("local", ""))["version"] == "0.2.10"
    row = flow_install.check(("local", "0.2.2"))
    assert row["version"] == "0.2.2" and row["commit"] == ""
    reply = encode({"flow": row})
    assert flow_check.parse(reply, local=True)["flow"] == row
    with pytest.raises(flow_check.Failure):
        flow_check.parse(reply)
    with pytest.raises(Rejected):
        flow_install.check(("local", "0.2.3"))
    (tmp_path / "PairModels" / row["manifest"] / "manifest.json").write_bytes(b"{}")
    with pytest.raises(Rejected):
        flow_install.check(("local", "0.2.2"))


def test_removed_installed_lookup_cannot_contact_source(monkeypatch):
    from autosali.abi import flow_install
    from autosali.control import flow_check

    monkeypatch.setattr(flow_install.flow_source, "source", lambda: pytest.fail("意外联网"))
    assert not flow_check.valid_lookup("installed", "")
    with pytest.raises(Rejected, match="不支持的模型查询"):
        flow_install.check(("installed", ""))
