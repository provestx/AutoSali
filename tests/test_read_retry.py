"""只在读链路故障注入。测试不接触用户授权、不联网，不进入交易入口。"""

import ssl
import subprocess
from contextlib import nullcontext
from http.client import IncompleteRead, RemoteDisconnected
from types import SimpleNamespace

import httpx
import pytest
from test_model_source import CDN, CHECK, DUMMY, Feed, action
from test_update import fixture

from autosali.settings import Rejected
from autosali.updates import delivery, model_source, reads
from autosali.updates.manager import Manager
from autosali.updates.payload import sha

ASSET = "/asset?signature=example-only"
BRANCH = "/branches/main"


@pytest.fixture(autouse=True)
def delays(monkeypatch):
    waits = []
    monkeypatch.setattr(reads, "time", SimpleNamespace(monotonic=lambda: 0, sleep=waits.append))
    return waits


@pytest.fixture
def remote(monkeypatch):
    feed = Feed()
    feed.credentials = []

    def secret():
        feed.credentials.append(1)
        return DUMMY

    monkeypatch.setattr(model_source, "HTTPSConnection", feed.connection)
    monkeypatch.setattr(model_source, "_secret", secret)
    monkeypatch.setattr(delivery.httpx, "stream", lambda *a, **kw: nullcontext(httpx.Response(404)))
    return feed


def interrupt(feed, path, *failures):
    previous = feed.routes[path]
    events = iter([*failures, previous])
    feed.routes[path] = lambda: next(events, previous)


@pytest.mark.parametrize(
    "error",
    [
        RemoteDisconnected(DUMMY),
        ssl.SSLEOFError(DUMMY),
        ssl.SSLSyscallError(DUMMY),
        TimeoutError(DUMMY),
        ConnectionResetError(DUMMY),
        IncompleteRead(b"partial"),
        (408, b"", {}),
        (500, b"", {}),
        (502, b"", {}),
        (503, b"", {}),
        (504, b"", {}),
        (200, b"partial", {"Content-Length": "500"}),
    ],
)
def test_private_transient_retries_once_and_rechecks_head(remote, delays, error):
    interrupt(remote, ASSET, error)
    assert "私有仓库读取成功" in delivery.verify_model_access()
    assert delays == [0.5] and remote.credentials == [1]
    assert remote.calls.count((CDN, ASSET)) == 2
    assert remote.calls.count((model_source.API, "/releases/assets/39")) == 1
    assert remote.calls[-1] == (model_source.API, BRANCH)


def test_failed_read_never_replays_install_or_commit(tmp_path, remote, delays, monkeypatch):
    steps = []
    m = Manager(tmp_path, tmp_path, steps.append)
    _, offer = m.execute(CHECK)
    remote.calls.clear()
    remote.credentials.clear()
    interrupt(remote, BRANCH, RemoteDisconnected(), TimeoutError())
    interrupt(remote, ASSET, IncompleteRead(b"part"), (502, b"", {}))
    calls = []
    for name in ("import_model", "commit"):
        fn = getattr(m, name)

        def wrapped(*args, fn=fn, name=name, **kw):
            calls.append(name)
            return fn(*args, **kw)

        monkeypatch.setattr(m, name, wrapped)
    m.execute(action(offer))
    assert delays == [0.5, 1.5, 0.5, 1.5] and remote.credentials == [1]
    assert calls == ["import_model", "commit"]
    assert m.report()["model"]["digest"] == offer["digest"]
    assert len([m for m in steps if "重新读取" in m]) == 4
    assert DUMMY not in str(steps) and "example-only" not in m.index.read_text()


def test_failed_state_write_is_never_retried(tmp_path, remote, delays, monkeypatch):
    m = Manager(tmp_path, tmp_path)
    old = fixture("0.9")
    m.import_model(old, sha(old))
    _, offer = m.execute(CHECK)
    before = m.index.read_bytes()
    attempts = []
    interrupt(remote, ASSET, TimeoutError())

    def commit(*args, **kwargs):
        attempts.append(True)
        raise ConnectionResetError("local state")

    monkeypatch.setattr(m, "commit", commit)
    with pytest.raises(ConnectionResetError, match="local state"):
        m.execute(action(offer))
    assert len(attempts) == 1 and delays == [0.5]
    assert m.index.read_bytes() == before and m.report()["model"]["digest"] == sha(old)
    assert not (m.space / "models" / offer["digest"]).exists()


def test_changed_head_during_cdn_retry_blocks_activation(tmp_path, remote, delays):
    m = Manager(tmp_path, tmp_path)
    _, offer = m.execute(CHECK)

    def after_failure():
        remote.branch["commit"]["sha"] = "d" * 40
        return remote.raw

    results = iter([TimeoutError(), after_failure])

    def reply():
        item = next(results)
        return item() if callable(item) else item

    remote.routes[ASSET] = reply
    with pytest.raises(Rejected, match="版本或摘要已变更"):
        m.execute(action(offer))
    assert delays == [0.5] and "model" not in m.state
    assert not (m.space / "models").exists()


def test_operation_cap_spans_different_gets_and_leaves_existing_untouched(tmp_path, remote, delays):
    m = Manager(tmp_path, tmp_path)
    old = fixture("0.9")
    m.import_model(old, sha(old))
    _, offer = m.execute(CHECK)
    before = m.index.read_bytes()
    for path in ("", BRANCH, "/git/trees/" + remote.root):
        interrupt(remote, path, ConnectionResetError(), TimeoutError())
    with pytest.raises(Rejected, match="网络") as error:
        m.execute(action(offer))
    assert len(delays) == 4 and "授权" not in str(error.value)
    assert m.index.read_bytes() == before and m.report()["model"]["digest"] == sha(old)


@pytest.mark.parametrize(
    "response,pattern",
    [
        ((401, b"", {}), "钥匙串"),
        ((403, b"", {}), "钥匙串"),
        ((404, b"", {}), "钥匙串"),
        ((403, b"", {"X-RateLimit-Remaining": "0"}), "配额"),
        ((429, b"", {}), "配额"),
        ((503, b"", {"Retry-After": "90"}), "网络"),
        (ssl.SSLCertVerificationError(DUMMY), "证书"),
    ],
)
def test_permanent_private_response_has_no_retry(remote, delays, response, pattern):
    remote.routes[""] = response
    with pytest.raises(Rejected, match=pattern) as exc:
        delivery.fetch("model")
    assert DUMMY not in str(exc.value) and not delays
    assert remote.credentials == [1] and len(remote.calls) == 1


@pytest.mark.parametrize("failure", ["hash", "manifest", "signature", "redirect"])
def test_unsafe_or_unverified_data_never_retried(remote, delays, failure):
    if failure == "hash":
        remote.routes[ASSET] = b"!" + remote.raw[1:]
    if failure == "signature":
        remote.branch["commit"]["commit"]["verification"]["verified"] = False
    if failure == "manifest":
        remote.index["manifest_sha256"] = "0" * 64
        remote.build()
    if failure == "redirect":
        remote.routes["/releases/assets/39"] = (
            302,
            b"",
            {"Location": "https://example.invalid/elsewhere"},
        )
    with pytest.raises(Rejected):
        delivery.verify_model_access()
    assert not delays


def test_interrupted_anonymous_api_not_misreported_as_credentials(remote, delays, monkeypatch):
    calls = []

    def down(*a, **kw):
        calls.append(True)
        raise httpx.RemoteProtocolError("unexpected EOF " + DUMMY)

    monkeypatch.setattr(delivery.httpx, "stream", down)
    with pytest.raises(Rejected, match="网络") as exc:
        delivery.fetch("model")
    assert DUMMY not in str(exc.value) and "授权" not in str(exc.value)
    assert len(calls) == 3 and delays == [0.5, 1.5] and not remote.credentials


def test_anonymous_eof_then_private_challenge_preserves_credential_boundary(
    remote, delays, monkeypatch
):
    calls = []

    def challenge(*args, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            raise httpx.ConnectError("SSL_ERROR_SYSCALL")
        return nullcontext(httpx.Response(404))

    monkeypatch.setattr(delivery.httpx, "stream", challenge)
    assert delivery.fetch("model")["digest"] == sha(remote.raw)
    assert delays == [0.5] and remote.credentials == [1]


def test_anonymous_tls_verification_never_retried(remote, delays, monkeypatch):
    def fail(*args, **kwargs):
        raise httpx.ConnectError("connect failed") from ssl.SSLCertVerificationError(DUMMY)

    monkeypatch.setattr(delivery.httpx, "stream", fail)
    with pytest.raises(Rejected, match="证书"):
        delivery.fetch("model")
    assert not delays and not remote.credentials


def test_gh_api_eof_retry_without_repeating_anonymous_request(remote, delays, monkeypatch):
    calls = []

    def command(args, **kw):
        assert args[:2] == ["/usr/bin/gh", "api"] and kw["capture_output"] is True
        assert kw["cwd"] == "/" and kw["env"] == delivery.github_cli.environment()
        calls.append(True)
        if len(calls) == 1:
            raise subprocess.CalledProcessError(1, args, stderr=b"gh: unexpected EOF")
        return SimpleNamespace(stdout=b'{"commit":{"sha":"test"}}')

    monkeypatch.setattr(delivery.github_cli, "executable", lambda: "/usr/bin/gh")
    monkeypatch.setattr(delivery.subprocess, "run", command)
    assert delivery.github_main("software") == {"sha": "test"}
    assert len(calls) == 2 and delays == [0.5] and not remote.credentials


@pytest.mark.parametrize(
    "detail,match,retries",
    [
        (b"OpenSSL SSL_connect: SSL_ERROR_SYSCALL", "网络", 2),
        (b"fatal: early EOF", "网络", 2),
        (b"curl 56 unexpected disconnect", "网络", 2),
        (b"fatal: Authentication failed", "授权", 0),
        (b"could not read Username", "授权", 0),
        (b"HTTP 429", "配额", 0),
        (b"SSL certificate problem", "证书", 0),
    ],
)
def test_git_read_error_classification_and_bounds(monkeypatch, delays, detail, match, retries):
    original = subprocess.run
    invocations = []

    def git(args, **kw):
        if args[0] == "git":
            invocations.append(args[9])
            if "fetch" in args:
                raise subprocess.CalledProcessError(
                    128, args, stderr=detail + b" " + DUMMY.encode()
                )
        return original(args, **kw)

    monkeypatch.setattr(delivery.subprocess, "run", git)
    with pytest.raises(Rejected, match=match) as exc:
        delivery.fetch("software")
    assert len(delays) == retries and invocations == ["init", "remote"] + ["fetch"] * (1 + retries)
    assert DUMMY not in str(exc.value)


def test_deadline_prevents_late_retry(delays, monkeypatch):
    budget = reads.ReadBudget()
    budget.end = 0.4
    calls = []

    def fail(timeout):
        calls.append(timeout)
        raise TimeoutError

    with pytest.raises(Rejected, match="网络"):
        budget.read(fail)
    assert calls == [0.4] and not delays
    budget.end = 15

    def late_read(timeout):
        monkeypatch.setattr(reads.time, "monotonic", lambda: 16)
        return b"must be discarded"

    with pytest.raises(Rejected, match="网络"):
        budget.read(late_read)


def test_cli_does_not_write_an_event_after_ambiguous_write(tmp_path, remote, monkeypatch):
    from autosali.updates import __main__ as entry

    m = Manager(tmp_path, tmp_path)
    old = fixture("0.9")
    m.import_model(old, sha(old))
    _, offer = m.execute(CHECK)
    before = m.index.read_bytes()
    commits = []
    replies = []

    def uncertain(self, *args, **kwargs):
        commits.append(True)
        raise TimeoutError(DUMMY)

    monkeypatch.setattr(Manager, "commit", uncertain)
    monkeypatch.setattr(entry, "directory", lambda: tmp_path)
    monkeypatch.setattr(entry, "emit", lambda **d: replies.append(d))
    assert entry.perform(action(offer)) == 1
    assert commits == [True] and DUMMY not in str(replies)
    assert replies[-1]["state"]["model"]["digest"] == sha(old)
    assert m.index.read_bytes() == before


def test_git_recovers_both_main_and_tag(tmp_path, github_record, monkeypatch, delays):
    from test_update import publish_tag, release

    from autosali.updates.manager import write_files

    repo = tmp_path / "source"
    repo.mkdir()
    write_files(repo, release("0.5.99"))
    for step in (["init", "-b", "main"], ["add", "."], ["commit", "-m", "local fixture"]):
        subprocess.run(
            ["git", "-c", "user.name=fixture", "-c", "user.email=qa@localhost", *step],
            cwd=repo,
            check=True,
            capture_output=True,
        )
    publish_tag(repo, tmp_path / "archives")
    github_record(repo)
    monkeypatch.setitem(delivery.REMOTE, "software", repo.as_uri())
    original = subprocess.run
    attempted = []

    def git(args, **kwargs):
        if args[0] == "git" and "fetch" in args:
            attempted.append(args[-1])
            if attempted.count(args[-1]) == 1:
                raise subprocess.CalledProcessError(128, args, stderr=b"SSL_ERROR_SYSCALL")
        return original(args, **kwargs)

    monkeypatch.setattr(delivery.subprocess, "run", git)
    offer = delivery.fetch("software")
    assert offer["version"] == "0.5.99" and delays == [0.5, 0.5] and len(attempted) == 4
