"""隔离的策略更新器、启动门槛与会话冻结，不接入账户、模型或远端。"""

import subprocess
import sys
from contextlib import closing
from dataclasses import asdict, replace
from decimal import Decimal as D
from threading import Event, Thread

import httpx
import pytest

from autosali.demo_three_strategy import direction
from autosali.settings import Rejected
from autosali.strategies import library, source
from autosali.strategies.contract import BASELINE, INDEX, FrozenStrategy, Rule, catalog, encode
from autosali.strategies.library import StrategyLibrary
from autosali.updates.payload import decode, sha

pytestmark = pytest.mark.usefixtures("historical_strategy_client")

BALANCED = replace(BASELINE, id="balanced", longPercent=54, shortPercent=46, floorBps=5)
EXPLORE = replace(BASELINE, id="explore", longPercent=52, shortPercent=48, floorBps=0)
RULES = [BASELINE, BALANCED, EXPLORE]
VIEW = {
    "source": "okx_demo",
    "state": "paused",
    "verified": True,
    "canThree": True,
    "environment": "demo",
    "pending": False,
    "hasPosition": False,
    "finishing": False,
    "orderAccess": False,
    "startedAt": None,
}
GATE = {"view": VIEW, "confirmed": True, "risk_verified": True, "horizon_seconds": 180}


def action(op, state, rule):
    return {"op": op, "token": state["token"], "confirmed": True, "digest": rule.digest}


class GitHub:
    def __init__(self):
        self.calls = []
        self.release(RULES, 1)

    def release(self, rules, revision):
        manifest = {"schema": INDEX, "revision": revision, "entries": [r.entry() for r in rules]}
        commit = f"{revision:040x}"
        self.message = "AutoSali-Strategies-SHA256: " + sha(encode(manifest))
        self.record = {
            "name": source.BRANCH,
            "commit": {
                "sha": commit,
                "author": {"id": 306046961},
                "committer": {"id": 19864447},
                "commit": {
                    "tree": {"sha": "f" * 40},
                    "verification": {"verified": True, "reason": "valid"},
                    "message": self.message,
                },
            },
        }
        self.base = source._base(commit)
        self.files = {
            self.base + "/manifest.json": encode(manifest),
            **{f"{self.base}/{r.id}/{r.version}.json": encode(asdict(r)) for r in rules},
        }

    def stream(self, method, url, **options):
        assert method == "GET" and not options["follow_redirects"] and not options["trust_env"]
        assert options["headers"] == {"Accept-Encoding": "identity"}
        self.calls.append(url)
        data = encode(self.record) if url == source.HEAD else self.files[url]
        return closing(httpx.Response(200, stream=httpx.ByteStream(data)))


@pytest.fixture
def remote(monkeypatch):
    git = GitHub()
    monkeypatch.setattr(source.httpx, "stream", git.stream)
    return git


def test_update_while_running_and_restore_by_original_receipt(tmp_path, remote, monkeypatch):
    app = StrategyLibrary(tmp_path)
    first = app.execute({"op": "status"})
    assert first["selected"] is None and not remote.calls
    app.execute(action("select", first, BASELINE))
    original = app.freeze(identity=FrozenStrategy(BASELINE).identity, **GATE)
    p, r = D(".54"), D(7)
    assert original.compare(p, r) == ("flat", "flat")
    checked = app.execute({"op": "check"})
    assert len(remote.calls) == 2 and sum(row["installed"] for row in checked["rows"]) == 1
    with pytest.raises(Rejected):
        app.execute(action("select", checked, BALANCED))
    installed = app.execute(action("install", checked, BALANCED))
    assert remote.calls[-1].endswith("/balanced/1.0.0.json") and len(remote.calls) == 5
    assert installed["selected"] == BASELINE.digest
    selected = app.execute(action("select", installed, BALANCED))
    assert original.compare(p, r) == ("flat", "flat")
    session = app.freeze(identity=FrozenStrategy(BALANCED).identity, **GATE)
    assert session.compare(p, r) == ("long", "flat")
    assert session.compare(D(".46"), D(-6)) == ("short", "flat")
    assert session.compare(p, D(5)) == ("flat", "flat")
    updated = replace(BALANCED, version="1.1.0", floorBps=8)
    remote.release([*RULES, updated], 2)
    new = app.execute({"op": "check"})
    assert new["rows"][1]["newerAvailable"] and selected["selected"] == new["selected"]
    installed = app.execute(action("install", new, updated))
    assert installed["selected"] == BALANCED.digest
    changed = app.execute(action("select", installed, updated))
    assert session.compare(p, r) == ("long", "flat")
    assert app.freeze(identity=FrozenStrategy(updated).identity, **GATE).compare(p, r) == (
        "flat",
        "flat",
    )
    resumed = dict(
        GATE,
        view=dict(VIEW, startedAt=100, threeMinute=True),
        resume_record={"startedAt": 100, "strategy": session.identity},
    )
    monkeypatch.setattr(source, "_get", lambda *_: pytest.fail("离线恢复不能请求网络"))
    assert StrategyLibrary(tmp_path).freeze(identity=session.identity, **resumed) == session
    with pytest.raises(Rejected):
        app.freeze(identity=FrozenStrategy(updated).identity, **resumed)
    with pytest.raises(Rejected):
        app.freeze(identity=session.identity, **GATE)
    with pytest.raises(Rejected):
        app.execute(action("rollback", changed, BASELINE))
    reverted = app.execute(action("rollback", changed, BALANCED))
    assert reverted["selected"] == BALANCED.digest
    assert app.execute({"op": "status"}) == reverted
    assert [p.name for p in tmp_path.iterdir()] == ["strategies"]
    assert (tmp_path / "strategies/library.json").stat().st_mode & 0o777 == 0o600


def test_no_lock_over_network_or_stale_install(tmp_path, remote, monkeypatch):
    app = StrategyLibrary(tmp_path)
    checked = app.execute({"op": "check"})
    waiting, finish = Event(), Event()
    original = source.download

    def pause(*args):
        waiting.set()
        assert finish.wait(3)
        original(*args)

    monkeypatch.setattr(source, "download", pause)
    rejected = []

    def install():
        try:
            app.execute(action("install", checked, EXPLORE))
        except Rejected as exc:
            rejected.append(exc)

    thread = Thread(target=install)
    thread.start()
    assert waiting.wait(3)
    chosen = app.execute(action("select", checked, BASELINE))
    finish.set()
    thread.join(4)
    assert not thread.is_alive() and rejected
    assert app.execute({"op": "status"}) == chosen


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", "../../x"),
        ("id", "https://example.org"),
        ("id", "balanced; echo"),
        ("id", "explore\n"),
        ("engine", "eval"),
        ("schema", "unknown"),
        ("version", "01.0.0"),
        ("minApp", "0.7.0"),
        ("horizonSeconds", 86400),
        ("horizonSeconds", 180.0),
        ("longPercent", True),
        ("shortPercent", 40),
        ("comparisonBps", 0),
        ("floorBps", -1),
        ("maxPositions", 2),
        ("maxPositions", True),
        ("code", "import os"),
        ("command", "sh"),
        ("model", "model.json"),
        ("orderAccess", True),
        ("credential", "test"),
        ("url", "https://example.org"),
        ("chmod", 511),
        ("path", "/etc"),
    ],
)
def test_strict_even_for_signed_data(field, value):
    with pytest.raises(Rejected):
        Rule.parse({**asdict(BALANCED), field: value})


def test_conservative_matches_original_and_numeric_edges():
    for p in map(D, ["0", ".45", ".4501", ".52", ".5499", ".55", "1"]):
        for r in map(D, ["-11", "-10", "0", "10", "11"]):
            test, comparison = FrozenStrategy(EXPLORE).compare(p, r)
            assert comparison == direction(p, r, comparison=True)
            if r == 0:
                assert test == "flat"
    for p, r in [(D(-1), D(1)), (D("NaN"), D(0)), (D(".8"), D("Infinity")), (0.5, 3)]:
        with pytest.raises(Rejected):
            FrozenStrategy(EXPLORE).compare(p, r)
    with pytest.raises(Rejected):
        Rule.parse(asdict(replace(BASELINE, floorBps=0)))
    with pytest.raises(Rejected):
        catalog({"schema": INDEX, "revision": 1, "entries": [BASELINE.entry()] * 2})


@pytest.mark.parametrize(
    "bad", ["author", "committer", "signature", "message", "branch", "digest", "repeat"]
)
def test_untrusted_publication(tmp_path, remote, bad):
    record = remote.record["commit"]
    if bad in ("author", "committer"):
        record[bad]["id"] += 1
    elif bad == "signature":
        record["commit"]["verification"]["verified"] = False
    elif bad == "branch":
        remote.record["name"] = "main"
    elif bad == "digest":
        remote.files[remote.base + "/manifest.json"] += b" "
    else:
        record["commit"]["message"] = "" if bad == "message" else (remote.message + "\n") * 2
    with pytest.raises(Rejected):
        StrategyLibrary(tmp_path).execute({"op": "check"})
    assert not (tmp_path / "strategies/library.json").exists()


@pytest.mark.parametrize(
    "status,headers,data",
    [
        (302, {"Location": "https://example.org"}, b"a"),
        (403, {}, b"a"),
        (200, {"Content-Encoding": "gzip"}, b"a"),
        (200, {"Content-Length": "7"}, b"a"),
        (200, {}, b"x" * 21),
        (200, {}, b""),
    ],
)
def test_http_failures(monkeypatch, status, headers, data):
    monkeypatch.setattr(
        source.httpx,
        "stream",
        lambda *a, **kw: closing(
            httpx.Response(status, headers=headers, stream=httpx.ByteStream(data))
        ),
    )
    with pytest.raises(Rejected):
        source._get(source.HEAD, 20)


def test_incompatible_and_non_append_only(tmp_path, remote):
    future = replace(BALANCED, version="1.0.1", minApp="0.5.99")
    remote.release([*RULES, future], 2)
    app = StrategyLibrary(tmp_path)
    checked = app.execute({"op": "check"})
    assert not checked["rows"][-1]["compatible"]
    with pytest.raises(Rejected):
        app.execute(action("install", checked, future))
    for rules, num in [(RULES, 1), ([*RULES, replace(future, floorBps=3)], 3), (RULES, 4)]:
        remote.release(rules, num)
        with pytest.raises(Rejected):
            app.execute({"op": "check"})
        assert app.execute({"op": "status"}) == checked


def test_corruption_stale_request_atomicity_and_replacement(tmp_path, remote, monkeypatch):
    app = StrategyLibrary(tmp_path)
    checked = app.execute({"op": "check"})
    install = action("install", checked, BALANCED)
    path = tmp_path / "strategies/library.json"
    before = path.read_bytes()
    for bad in (False, 1, "true", None):
        with pytest.raises(Rejected):
            app.execute(dict(install, confirmed=bad))
    remote.files[remote.base + "/balanced/1.0.0.json"] += b"!"
    with pytest.raises(Rejected):
        app.execute(install)
    remote.release(RULES, 2)
    with pytest.raises(Rejected):
        app.execute(install)
    remote.release(RULES, 1)

    def interrupt(*args):
        raise OSError("中断")

    monkeypatch.setattr(library.os, "replace", interrupt)
    with pytest.raises(OSError):
        app.execute(install)
    assert path.read_bytes() == before and not list(path.parent.glob("*.pending"))
    path.write_bytes(before.replace(b"balanced", b"explore"))
    with pytest.raises(Rejected):
        app.execute({"op": "status"})


@pytest.mark.parametrize("target", ["strategies", "strategies/library.json"])
def test_no_symlinks(tmp_path, target):
    victim = tmp_path / "external"
    victim.mkdir()
    link = tmp_path / target
    link.parent.mkdir(mode=0o700, exist_ok=True)
    link.symlink_to(victim)
    with pytest.raises(Rejected):
        StrategyLibrary(tmp_path).execute({"op": "status"})
    assert not list(victim.iterdir())


def test_start_requires_separate_approval_and_original_guards(tmp_path):
    app = StrategyLibrary(tmp_path)
    opts = dict(GATE, identity=FrozenStrategy(BASELINE).identity)
    with pytest.raises(Rejected):
        app.freeze(**opts)
    app.execute(action("select", app.execute({"op": "status"}), BASELINE))
    for changes in [
        {"risk_verified": False},
        {"confirmed": 1},
        {"horizon_seconds": 86400},
        {"identity": dict(opts["identity"], strategyVersion="1.1.0")},
    ]:
        with pytest.raises(Rejected):
            app.freeze(**{**opts, **changes})
    for key, value in VIEW.items():
        bad = not value if type(value) is bool else "live"
        with pytest.raises(Rejected):
            app.freeze(**dict(opts, view={**VIEW, key: bad}))


@pytest.mark.parametrize(
    "request_bytes",
    [
        b'{"op":"select","op":"status"}',
        b'{"op":"check","url":"do-not-echo"}',
        b'{"op":"install","confirmed":true}',
        b'{"op":"start"}',
        b'{"op":"status"}' + b" " * 2048,
    ],
)
def test_real_entry_no_extra_or_repeated_fields(tmp_path, request_bytes):
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-m", "autosali.strategies"],
        env={"AUTOSALI_ENV": "demo", "AUTOSALI_HOME": str(tmp_path)},
        input=request_bytes,
        capture_output=True,
        check=False,
        timeout=8,
    )
    assert result.returncode == 1 and decode(result.stdout)["ok"] is False
    assert b"do-not-echo" not in result.stdout and not result.stderr
    assert not list(tmp_path.iterdir())
