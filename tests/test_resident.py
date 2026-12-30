"""仅匿名夹具、临时目录及内存测试包。无授权读取、网络写入或真实交易。"""

from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from test_candle_preheat import NAMES, Feed, T
from test_demo_fifteen import Frozen

from autosali import resident
from autosali.demo_target_market import Market
from autosali.okx import features
from autosali.okx.wire import Endpoint
from autosali.settings import Rejected
from autosali.updates import deployment, renewal, targets
from autosali.updates.manager import Manager
from autosali.updates.payload import sha

OLD = {
    "schema": "provmo.simulation.bcd.index.v4",
    "version": "0.2.1",
    "revision": 4,
    "first": T - 900000,
    "until": T,
    "digest": sha(b"original"),
    "targetPolicy": {"maximum_seats": 5},
    "commit": "a" * 40,
}
NEW = dict(
    OLD,
    schema=targets.RENEWABLE,
    first=T,
    until=T + 900000,
    revision=5,
    digest=sha(b"later"),
    commit="b" * 40,
    renewal=targets.RENEWAL,
)


def test_get_only_no_private_routes():
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: pytest.fail("unexpected network"))
    ) as client:
        reader = resident.Public(client)
        assert reader.keys is None
        for endpoint in Endpoint:
            if endpoint not in (Endpoint.TIME, Endpoint.PUBLIC, Endpoint.TICKERS):
                with pytest.raises(Rejected):
                    reader.get(endpoint)


def test_observation_anonymous_previous_handoff_no_order(monkeypatch, tmp_path):
    monkeypatch.setattr(features, "INTERVAL", 0)
    feed = Feed()
    feed.demo_catalog = feed.public_catalog = {
        "code": "0",
        "data": feed.products,
        "received_ms": feed.at,
    }
    prices = {name: (100 - i, 1, feed.at) for i, name in enumerate(NAMES)}
    public = SimpleNamespace(
        scan=lambda: (prices, len(prices)),
        server_ms=feed.now,
        features=feed,
        products=feed.products,
    )
    monkeypatch.setattr(resident, "quotes", lambda *_: prices)
    frozen = Frozen()
    frozen.capability = replace(frozen.capability, first=T - 900000, until=T + 900000)
    frozen.valid = lambda t: t == T
    observation = resident.Observation(frozen, tmp_path)
    assert observation.step(public)["eligible"] == len(NAMES)
    ready = feed.finish(observation.market)
    assert set(ready) == set(NAMES)
    feed.at = T - 4200
    result = observation.step(public)
    assert result["phase"] == "complete" and result["latest"]["count"] == len(NAMES) > 5
    assert {p["instId"] for p in result["latest"]["rows"]} == set(NAMES)
    assert observation.step(public)["latest"] == result["latest"]
    monkeypatch.setattr(resident.Thread, "start", lambda self: None)
    worker = resident.Resident(tmp_path)
    worker.observation = observation
    handoff = worker.yield_market()
    assert worker.busy and worker.observation is None
    worker.close()
    target = Market(tmp_path)
    target.series, target.pages, target.previous = handoff
    assert not target.ready and not target.candidates and not target.catalog
    assert all(name in target.series for name in NAMES)


@pytest.fixture
def home(tmp_path, monkeypatch):
    mgr = Manager(tmp_path, renewal.ROOT)
    mgr.commit("model", "offline", deployment=OLD, followDeployment=True)
    deployment._file(tmp_path, OLD["digest"]).write_bytes(b"original")
    monkeypatch.setattr(
        renewal, "discover", lambda *a, **k: (NEW, b"later" if k.get("download") else None)
    )

    def verified(raw, offer, at):
        assert sha(raw) == offer["digest"]
        return {"runtime": targets.DYNAMIC}

    monkeypatch.setattr(renewal, "verify", verified)
    monkeypatch.setattr(deployment, "verify", verified)
    return tmp_path


def test_activate_only_at_first_uncovered_target_and_explicit_rollback(home):
    renewal.stage(home, object())
    cfg = renewal.state(home)
    assert cfg["deployment"] == OLD and cfg["nextDeployment"] == NEW
    assert not renewal.activate(home, T - 900001)
    assert renewal.activate(home, T - 900000)
    assert not renewal.activate(home, T - 1)
    state = renewal.state(home)
    assert state["deployment"] == NEW and state["priorDeployment"] == OLD
    assert cfg["deployment"] == OLD
    mgr = Manager(home, renewal.ROOT)
    mgr.execute(
        {
            "op": "rollbackDeployment",
            "channel": "model",
            "confirmed": True,
            "digest": OLD["digest"],
            "target": OLD["commit"],
        }
    )
    assert not mgr.state["followDeployment"] and mgr.state["deployment"] == OLD
    renewal.stage(home, object())
    assert not renewal.state(home).get("nextDeployment")


@pytest.mark.parametrize(
    "changed",
    [
        {"schema": OLD["schema"]},
        {"revision": 3},
        {"digest": OLD["digest"]},
        {"targetPolicy": {"maximum_seats": 6}},
        {"until": OLD["until"]},
        {"renewal": dict(targets.RENEWAL, running_session=True)},
        {"renewal": dict(targets.RENEWAL, running_session=0)},
        {"renewal": None},
    ],
)
def test_reject_incompatible_successor(changed):
    with pytest.raises(Rejected):
        renewal.suitable(OLD, NEW | changed)


def test_old_permissions_unchanged():
    assert not targets.renewal(dict(OLD, auto_install=False))
    assert targets.renewal(dict(NEW, auto_install=True))
    for x in [
        dict(OLD, auto_install=True),
        dict(OLD, renewal=targets.RENEWAL, auto_install=False),
        dict(NEW, auto_install=False),
    ]:
        with pytest.raises(Rejected):
            targets.renewal(x)


def test_disable_during_download_wins(home, monkeypatch):
    def fetch(*args, **kwargs):
        if kwargs.get("download"):
            mgr = Manager(home, renewal.ROOT)
            mgr.execute(
                {
                    "op": "pinDeployment",
                    "channel": "model",
                    "confirmed": True,
                    "digest": OLD["digest"],
                }
            )
        return NEW, b"later"

    monkeypatch.setattr(renewal, "discover", fetch)
    renewal.stage(home, object())
    state = renewal.state(home)
    assert not state.get("nextDeployment") and not state["followDeployment"]
    assert not deployment._file(home, NEW["digest"]).exists()


def test_bad_stage_or_expired_no_switch(home):
    renewal.stage(home, object())
    assert not renewal.activate(home, T + 900000)
    assert not renewal.state(home).get("nextDeployment")
    renewal.stage(home, object())
    deployment._file(home, NEW["digest"]).write_bytes(b"bad")
    with pytest.raises(Rejected):
        renewal.activate(home, T - 100)
    assert renewal.state(home)["deployment"] == OLD
    assert not renewal.state(home).get("nextDeployment")
    renewal.stage(home, object())
    assert renewal.activate(home, T - 100)


def test_combined_check_both_fail_or_only_one(home, monkeypatch):
    from autosali.updates import model_library

    def fail(*_):
        raise Rejected("签名待核对")

    monkeypatch.setattr(deployment, "ModelSource", fail)
    monkeypatch.setattr(model_library, "execute", fail)
    mgr = Manager(home, renewal.ROOT)
    msg = {"op": "checkModels", "channel": "model"}
    with pytest.raises(Rejected, match="签名待核对"):
        mgr.execute(msg)
    monkeypatch.setattr(model_library, "execute", lambda *_: ("通用检查成功", None))
    status, _ = mgr.execute(msg)
    assert "通用检查成功" in status and "15 分钟检查失败" in status


def test_declaration_and_example_match_published_machine_contract():
    import json
    from pathlib import Path

    schema = json.loads(
        (Path(__file__).resolve().parents[1] / "docs/components-v1/abi/schema.json").read_bytes()
    )
    spec = schema["$defs"]["weightRenewal"]
    assert spec["additionalProperties"] is False
    assert set(spec["required"]) == set(targets.RENEWAL)
    assert {k: v["const"] for k, v in spec["properties"].items()} == targets.RENEWAL
    assert spec["examples"] == [targets.RENEWAL]


@pytest.mark.parametrize("fault", ["ok", "unsigned", "wrong_channel", "changed_after_check"])
def test_v5_release_discovery_and_pinned_body(monkeypatch, fault):
    import json

    from test_deployment_discovery import Releases

    from autosali.updates import replay_package

    src = Releases()
    oid = "8" * 40
    old_json = src._json
    index = src.indexes[oid]
    index.update(
        schema=targets.RENEWABLE,
        auto_install=True,
        renewal=targets.RENEWAL,
        target_policy={
            "schema": "provmo.okx.dynamic.v1",
            "universe": targets.UNIVERSE,
            "native_symbol": targets.BTC,
            "other_targets": "experimental-extrapolation",
            "instrument_fields": list(targets.META),
            "catalog_schema": "provmo.okx.demo.catalog.v1",
            "catalog_max_age_ms": 900000,
            "candidate_limit": None,
            "account_eligibility_required_by_host": True,
            "six_coin_mask_is_universe": False,
            "maximum_seats": 5,
            "horizon_seconds": 900,
            "orders_allowed": False,
            "real_money": False,
        },
    )
    if fault == "wrong_channel":
        index["renewal"] = dict(targets.RENEWAL, channel="other")
    pin = sha(json.dumps(index).encode())
    message = "" if fault == "unsigned" else "ProvMO-Simulation-R8-Index-SHA256: " + pin
    if fault == "changed_after_check":
        index["valid_until_ms"] += 1

    def get(path):
        if path == "/commits/" + oid:
            return {"commit": {"message": message}}
        return old_json(path)

    src._json = get
    monkeypatch.setattr(replay_package, "verified_commit", lambda doc: (oid, oid))
    if fault == "ok":
        offer, _ = replay_package.discover(src, deployment=True)
        assert offer["renewal"] == targets.RENEWAL and offer["schema"] == targets.RENEWABLE
    else:
        with pytest.raises(Rejected):
            replay_package.discover(src, deployment=True)


def test_gap_does_not_suppress_checks_or_replace_ready_successor(home, monkeypatch):
    monkeypatch.setattr(renewal, "now", lambda: T - 900001)
    gap = dict(NEW, first=T + 900000, until=T + 2700000, revision=6, digest=sha(b"gap"))
    assert renewal.needs_refresh(OLD, gap, T - 900001)
    assert not renewal.needs_refresh(OLD, NEW, T - 900001)
    assert renewal.needs_refresh(OLD, NEW, T)
    renewal.stage(home, object())
    monkeypatch.setattr(
        renewal, "discover", lambda *a, **k: (gap, b"gap" if k.get("download") else None)
    )
    renewal.stage(home, object())
    assert renewal.state(home)["nextDeployment"] == NEW
