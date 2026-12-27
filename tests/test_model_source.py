"""模拟 GitHub 只读响应，使用真实 HTTP 解析、校验、导入及回退。全程不读用户凭据。"""

import io
import json
import subprocess
from contextlib import nullcontext
from http.client import HTTPResponse
from types import SimpleNamespace
from zipfile import ZipFile

import httpx
import pytest
from test_update import fixture

from autosali.settings import Rejected
from autosali.updates import delivery
from autosali.updates import model_source as ms
from autosali.updates.manager import Manager
from autosali.updates.payload import sha

DUMMY = "test-only-not-a-real-secret"
PREFIX = "/repos/provestx/ProvMO"
CDN = "release-assets.githubusercontent.com"
TARGET = "https://" + CDN + "/asset?signature=example-only"
CHECK = {"op": "check", "channel": "model"}
PROBE = {"op": "verifyAccess", "channel": "model"}
REVERT = {"op": "revert", "channel": "model", "confirmed": True}


def action(offer):
    return {"op": "install", "channel": "model", "offer": offer, "confirmed": True}


def encoded(obj):
    return json.dumps(obj).encode()


class Feed:
    """按试验生成整套文件。网络层只能读本字典。"""

    def __init__(self, version="1.0"):
        self.calls = []
        self.raw = fixture(version)
        self.v = version
        self.routes = {}
        self.index = {
            "schema": "provmo.release.v1",
            "version": version,
            "bytes": len(self.raw),
            "sha256": sha(self.raw),
        }
        with ZipFile(io.BytesIO(self.raw)) as archive:
            for field in ("model", "manifest"):
                self.index[field + "_sha256"] = sha(archive.read(field + ".json"))
        self.name = "ProvMO-" + version + ".zip"
        self.asset = {
            "name": self.name,
            "size": len(self.raw),
            "id": 39,
            "state": "uploaded",
            "digest": "sha256:" + sha(self.raw),
            "url": "https://untrusted.invalid/ignore",
        }
        self.tag = "/releases/tags/v" + version
        self.release = {
            "tag_name": "v" + version,
            "draft": False,
            "prerelease": False,
            "assets": [self.asset],
        }
        self.routes[""] = {"id": 1512912257, "full_name": ms.REPO, "private": True}
        self.routes[self.tag] = self.release
        self.routes["/releases/assets/39"] = (302, b"", {"Location": TARGET})
        self.routes["/asset?signature=example-only"] = self.raw
        self.build()

    def build(self):
        def entry(path, content, kind="blob"):
            if kind == "blob":
                oid = ms._oid("blob", content)
                self.routes["/git/blobs/" + oid] = content
                return {
                    "type": kind,
                    "path": path,
                    "mode": "100644",
                    "sha": oid,
                    "size": len(content),
                }
            raw = b"".join(
                (e["mode"].lstrip("0") + " " + e["path"] + "\0").encode() + bytes.fromhex(e["sha"])
                for e in content
            )
            oid = ms._oid("tree", raw)
            self.routes["/git/trees/" + oid] = {"sha": oid, "tree": content, "truncated": False}
            return {"type": kind, "path": path, "mode": "040000", "sha": oid}

        self.package = entry(self.name, self.raw)
        self.current = entry("current.json", encoded(self.index))
        releases = entry("releases", [self.package, self.current], "tree")
        self.root = entry("", [releases], "tree")["sha"]
        self.branch = {
            "name": "main",
            "commit": {
                "sha": "a" * 40,
                "author": {"id": 306046961},
                "committer": {"id": 19864447},
                "commit": {
                    "tree": {"sha": self.root},
                    "verification": {"verified": True, "reason": "valid"},
                },
            },
        }
        self.routes["/branches/main"] = self.branch

    def connection(self, host, *, timeout, context):
        assert 0 < timeout <= 15 and context.check_hostname
        feed = self

        class Connection:
            def set_debuglevel(self, value):
                assert value == 0

            def request(self, method, path, headers):
                assert method == "GET" and DUMMY not in path and "Cookie" not in headers
                if host == ms.API:
                    assert path.startswith(PREFIX)
                    assert headers["Authorization"] == "Bearer " + DUMMY
                    path = path[len(PREFIX) :]
                else:
                    assert host == CDN and "Authorization" not in headers
                feed.calls.append((host, path))
                result = feed.routes[path]
                if callable(result):
                    result = result()
                if isinstance(result, BaseException):
                    raise result
                if isinstance(result, dict):
                    result = encoded(result)
                if isinstance(result, bytes):
                    result = (200, result, {})
                code, body, fields = result
                fields = {"Content-Length": str(len(body)), **fields}
                header = "".join(k + ": " + v + "\r\n" for k, v in fields.items())
                self.data = f"HTTP/1.1 {code} reply\r\n{header}\r\n".encode() + body

            def makefile(self, mode):
                return io.BytesIO(self.data)

            def getresponse(self):
                reply = HTTPResponse(self)
                reply.begin()
                return reply

            def close(self):
                pass

        return Connection()


@pytest.fixture
def feed(monkeypatch):
    endpoint = Feed()

    def anonymous(method, url, **kw):
        assert url == "https://api.github.com" + PREFIX + "/branches/main"
        assert method == "GET" and not kw["follow_redirects"] and "headers" not in kw
        return nullcontext(httpx.Response(404))

    monkeypatch.setattr(ms, "HTTPSConnection", endpoint.connection)
    monkeypatch.setattr(ms, "_secret", lambda: DUMMY)
    monkeypatch.setattr(delivery.httpx, "stream", anonymous)
    return endpoint


@pytest.mark.parametrize("mirror", ["missing", "direct", "redirect"])
def test_private_install_restore_offline(tmp_path, feed, mirror, monkeypatch):
    if mirror == "missing":
        feed.routes[feed.tag] = (404, b"", {})
    if mirror == "direct":
        feed.routes["/releases/assets/39"] = feed.raw
    m = Manager(tmp_path, tmp_path)
    assert "私有仓库读取成功" in m.execute(PROBE)[0]
    assert not m.index.exists()
    feed.calls.clear()
    _, offer = m.execute(CHECK)
    assert not any(p.startswith("/releases/") for _, p in feed.calls)
    assert offer["digest"] == sha(feed.raw)
    step = action(offer)
    with pytest.raises(Rejected, match="确认"):
        m.execute({**step, "confirmed": False})
    m.execute(step)
    assert (feed.calls[-1][0] == CDN) == (mirror == "redirect")
    assert (feed.calls[-1][1].startswith("/git/blobs/")) == (mirror == "missing")
    assert m.state["model"] == offer["digest"]
    feed.__init__("1.1")
    with pytest.raises(Rejected, match="变更"):
        m.execute(step)
    _, new = m.execute(CHECK)
    feed.routes[""] = (401, encoded({"message": DUMMY}), {})
    with pytest.raises(Rejected, match="钥匙串") as exc:
        m.execute(action(new))
    assert DUMMY not in str(exc.value) and m.state["model"] == offer["digest"]
    feed.__init__("1.1")
    m.execute(action(new))
    assert m.state["model"] == new["digest"]
    feed.routes[""] = TimeoutError(DUMMY)
    with pytest.raises(Rejected, match="网络"):
        m.execute(CHECK)
    monkeypatch.setattr(ms, "_secret", lambda: pytest.fail("离线操作不得读授权"))
    offline = Manager(tmp_path, tmp_path)
    assert (
        offline.report(sample="TEST-USDT-SWAP@2024-09-02")["model"]["replay"]["probability"] == 0.5
    )
    offline.execute(REVERT)
    assert offline.state["model"] == offer["digest"]
    offline.execute(REVERT)
    assert offline.state["model"] == new["digest"]
    assert DUMMY not in m.index.read_text() and "example-only" not in m.index.read_text()


def test_probe_public_then_private_no_install(feed, tmp_path):
    m = Manager(tmp_path, tmp_path)
    feed.routes[""]["private"] = False
    assert "转为私有后请再次验证" in m.execute(PROBE)[0]
    feed.routes[""]["private"] = True
    assert "私有仓库读取成功" in m.execute(PROBE)[0]
    assert not m.index.exists() and not (m.space / "models").exists()


@pytest.mark.parametrize(
    "location",
    [
        TARGET + DUMMY,
        "http://" + CDN + "/asset",
        "https://" + CDN + ".invalid/asset",
        "https://" + CDN + "@other.invalid/asset",
        "https://evil@" + CDN + "/asset",
        "https://" + CDN + ":8443/asset",
        "https://api.github.com/next",
        "https://" + CDN + "//other.invalid/path",
        "https://" + CDN + "/file#secret",
        "//other.invalid/path",
        TARGET.replace("/asset", "\\file"),
    ],
)
def test_redirects_not_followed(feed, location):
    feed.routes["/releases/assets/39"] = (302, b"", {"Location": location})
    with pytest.raises(Rejected):
        delivery.verify_model_access()
    assert all(host == ms.API for host, _ in feed.calls)


@pytest.mark.parametrize(
    "defect",
    [
        "repo",
        "signature",
        "other_tree",
        "truncated_tree",
        "symlink",
        "swapped_index",
        "pin",
        "draft",
        "prerelease",
        "tag",
        "duplicate_asset",
        "bad_digest",
        "size",
        "id",
        "bad_zip",
        "large",
        "short",
        "nested_redirect",
        "metadata_redirect",
        "rate_limit",
        "bad_manifest",
        "bad_weights",
    ],
)
def test_reject_without_activation_or_disclosure(feed, tmp_path, defect):
    m = Manager(tmp_path, tmp_path)
    old = fixture("0.9")
    m.import_model(old, sha(old))
    snapshot = m.index.read_bytes()
    if defect == "repo":
        feed.routes[""]["id"] = 0
    if defect == "signature":
        feed.branch["commit"]["commit"]["verification"]["verified"] = False
    if defect == "other_tree":
        feed.routes["/git/trees/" + feed.root]["tree"][0]["sha"] = "0" * 40
    if defect == "truncated_tree":
        feed.routes["/git/trees/" + feed.root]["truncated"] = True
    if defect == "symlink":
        feed.current["mode"] = "120000"
    if defect == "swapped_index":
        feed.routes["/git/blobs/" + feed.current["sha"]] = b"{}"
    if defect == "pin":
        feed.index["version"] = "0.1"
        feed.build()
    if defect == "draft":
        feed.release["draft"] = True
    if defect == "prerelease":
        feed.release["prerelease"] = True
    if defect == "tag":
        feed.release["tag_name"] = "v9.0"
    if defect == "duplicate_asset":
        feed.release["assets"].append(feed.asset)
    if defect == "bad_digest":
        feed.asset["digest"] = "sha256:" + "0" * 64
    if defect == "size":
        feed.asset["size"] += 1
    if defect == "id":
        feed.asset["id"] = True
    if defect == "bad_zip":
        feed.routes["/releases/assets/39"] = b"X" + feed.raw[1:]
    if defect == "large":
        feed.routes["/releases/assets/39"] = feed.raw + b"!"
    if defect == "short":
        feed.routes["/releases/assets/39"] = (200, b"!", {"Content-Length": str(len(feed.raw))})
    if defect == "nested_redirect":
        feed.routes["/asset?signature=example-only"] = (302, b"", {"Location": TARGET})
    if defect == "metadata_redirect":
        feed.routes[""] = (302, b"", {"Location": TARGET})
    if defect == "rate_limit":
        feed.routes[""] = (429, DUMMY.encode(), {})
    if defect in ("bad_manifest", "bad_weights"):
        feed.index["manifest_sha256" if defect == "bad_manifest" else "model_sha256"] = "0" * 64
        feed.build()
    with pytest.raises(Rejected) as exc:
        m.execute(PROBE)
    assert DUMMY not in str(exc.value) and "example-only" not in str(exc.value)
    assert m.index.read_bytes() == snapshot and m.report()["model"]["digest"] == sha(old)


@pytest.mark.parametrize("status", [0, 44, 51, 1, "timeout", "malformed"])
def test_credential_source_and_subprocess_isolation(monkeypatch, status):
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        assert DUMMY not in str(argv)
        assert set(kw["env"]) == {"HOME", "PATH", "GH_PROMPT_DISABLED", "GH_NO_UPDATE_NOTIFIER"}
        assert kw["stderr"] == kw["stdin"] == subprocess.DEVNULL and kw["timeout"] == 15
        if len(calls) == 1:
            assert argv == (
                "/usr/bin/security",
                "find-generic-password",
                "-s",
                ms.SERVICE,
                "-a",
                ms.REPO,
                "-w",
            )
            if status == "timeout":
                raise subprocess.TimeoutExpired(argv, 15, output=DUMMY.encode())
            if status == "malformed":
                return SimpleNamespace(returncode=0, stdout=b"a\nb")
            return SimpleNamespace(returncode=status, stdout=b"github_pat_" + DUMMY.encode())
        assert argv == ("/opt/homebrew/bin/gh", "auth", "token", "--hostname", "github.com")
        return SimpleNamespace(returncode=0, stdout=DUMMY.encode() + b"\n")

    monkeypatch.setattr(ms, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(ms.github_cli, "executable", lambda: "/opt/homebrew/bin/gh")
    monkeypatch.setattr(ms.subprocess, "run", run)
    if status in (0, 44):
        assert ms._secret() == ("github_pat_" + DUMMY if status == 0 else DUMMY)
    else:
        with pytest.raises(Rejected) as exc:
            ms._secret()
        assert DUMMY not in str(exc.value)
    assert len(calls) == (2 if status == 44 else 1)


@pytest.mark.parametrize("status", [401, 403, 404, 429, 302, 500])
def test_only_auth_errors_allow_login(feed, monkeypatch, status):
    monkeypatch.setattr(
        delivery.httpx, "stream", lambda *a, **kw: nullcontext(httpx.Response(status))
    )
    if status in (401, 403, 404, 429):
        assert delivery.fetch("model")["digest"] == sha(feed.raw)
    else:
        monkeypatch.setattr(ms, "_secret", lambda: pytest.fail("非授权问题不得取凭据"))
        with pytest.raises(Rejected):
            delivery.fetch("model")


def test_timed_out_or_expired_no_second_credential(feed, monkeypatch):
    attempts = []

    def authorize():
        attempts.append(True)
        return DUMMY

    monkeypatch.setattr(ms, "_secret", authorize)
    feed.routes["/branches/main"] = (403, DUMMY.encode(), {})
    with pytest.raises(Rejected, match="钥匙串"):
        delivery.fetch("model")
    assert len(attempts) == 1
    source = ms.ModelSource()
    source.reads.end = 0
    count = len(feed.calls)
    with pytest.raises(Rejected, match="网络"):
        source.identity()
    assert len(feed.calls) == count


@pytest.mark.parametrize("status", [0, 44])
def test_no_gh_or_special_item(monkeypatch, status):
    monkeypatch.setattr(ms, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(ms.github_cli, "executable", lambda: None)
    monkeypatch.setattr(
        ms.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=status, stdout=DUMMY.encode()),
    )
    with pytest.raises(Rejected, match="钥匙串"):
        ms._secret()
