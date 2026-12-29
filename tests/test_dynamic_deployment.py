"""固定发行物从只读隔离镜像提供，禁止把真实权重放入应用包。"""

import json
import os
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path

import pytest
from test_intent_abi import SYMS, T, bars, sample

from autosali.abi.runtime import Round, Snapshot
from autosali.demo_target_market import _spec, frozen_request
from autosali.settings import Rejected
from autosali.updates import deployment, historical, replay_contract, replay_package
from autosali.updates.manager import Manager
from autosali.updates.payload import read, sha
from autosali.updates.replay_operators import _technical
from autosali.updates.research_replay import BTC, ETH, MINUTE
from autosali.updates.streaming import Prefix
from autosali.updates.targets import META

PINS = (
    "da1a44dded156a531c9e6f7133a6d438c7d47f8a4f8f1ecfc03abc2bc07c6b98",
    "4e5dae647d370ed9ee55d1b439bb3ae42f1192ac29080beb5a85cf97e567c669",
    "9b4085cbbd1a98f50d7069dba556258fa5e9fe6085c399491c61ee61a303bb3c",
)


def test_public_prefix_is_independent():
    from test_account import swap

    target = T + 480 * MINUTE
    sym = SYMS[-1]
    f = Prefix(sym, target)
    rows = []
    for i in range(479):
        v = 100 + i % 17
        stamp = T + i * MINUTE
        rows.append(
            {
                "open_ms": stamp,
                "received_ms": stamp + MINUTE,
                "ready_ms": stamp + MINUTE,
                "confirmed": True,
                "open": v,
                "high": v + 1,
                "low": v - 1,
                "close": v,
                "volume": 1,
            }
        )
    with pytest.raises(Rejected):
        f.extend(BTC, rows)
    f.extend(sym, rows[:300])
    with pytest.raises(Rejected):
        f.extend(sym, rows[301:])
    f.extend(sym, rows[300:])
    seq = [tuple(row[k] for k in historical.OHLCV) for row in rows]
    assert f.freeze(target)["technical"] == _technical(seq, 1) + _technical(seq, 3)
    specs = {}
    for name in (sym, BTC, ETH):
        raw = swap(
            name.split("-")[0], instFamily=name[:-5], uly=name[:-5], listTime="1600000000000"
        )
        spec = _spec(raw, name, T)
        assert set(spec) == set(META)
        specs[name] = (spec, spec)
        for bad in (
            {"ruleType": "special"},
            {"expTime": str(T)},
            {"ctMult": "2"},
            {"listTime": str(T + MINUTE)},
            {"minSz": "0.15"},
        ):
            with pytest.raises(Rejected):
                _spec(raw | bad, name, T)
    with pytest.raises(Rejected, match="复制"):
        frozen_request(f, target, specs, {BTC: rows, ETH: rows})
    req = frozen_request(f, target, specs, {BTC: [r | {"close": 200} for r in rows], ETH: rows})
    assert req["request"]["primary"]["symbol"] == sym and req["request"]["extrapolate"] is True


def test_boundary_messages_have_no_extra_fields():
    model, policy = sample()
    cap = model.capability(900)
    run = Round(Snapshot(cap, policy, 5), T, SYMS)
    prediction = model.predict(BTC, 900, T, T - 4000, bars(BTC))
    intent = run.register(BTC, prediction, T - 3500, {}, Decimal(10))
    schema = json.loads(
        (Path(__file__).resolve().parents[1] / "docs/components-v1/abi/schema.json").read_bytes()
    )
    for name, message in (("prediction", prediction), ("intent", intent)):
        spec = schema["$defs"][name]
        assert set(asdict(message)) == set(spec["required"]) == set(spec["properties"])


@pytest.mark.skipif(
    not os.environ.get("TEST_BCD_MIRRORS"), reason="需按版本排列的独立 GitHub 只读镜像"
)
def test_three_signed_packages_and_offline_rollback(tmp_path, monkeypatch):
    folders = os.environ["TEST_BCD_MIRRORS"].split(os.pathsep)
    assert len(folders) == 3
    manager = Manager(tmp_path, tmp_path)
    monkeypatch.setattr(replay_package.ModelSource, "__init__", lambda self: None)
    previous = None
    for i, path in enumerate(folders):

        def transport(host, url, accept, limit, folder=Path(path), **kw):
            assert host == "api.github.com"
            return read(folder / "mirror" / (url.split("/")[-1] or "ProvMO"), limit)

        monkeypatch.setattr(replay_package.ModelSource, "_read", staticmethod(transport))
        offer, raw = replay_package.discover(
            replay_package.ModelSource(), deployment=True, download=True
        )
        assert sha(raw) == PINS[i]
        docs, info = replay_contract.deployment(raw, offer)
        assert info["verified"] == (8, 12, 15)[i]
        assert info["openUniverse"] == (i == 2)
        with pytest.raises(Rejected):
            deployment.verify(raw, offer, offer["until"])
        with pytest.raises(Rejected):
            deployment.verify(raw[:-1] + bytes([raw[-1] ^ 1]), offer, offer["first"])
        monkeypatch.setattr(deployment.time, "time_ns", lambda o=offer: o["first"] * 1000000)
        manager.execute({"op": "checkDeployment", "channel": "model"})
        manager.execute(
            {
                "op": "installDeployment",
                "channel": "model",
                "digest": offer["digest"],
                "target": offer["commit"],
                "confirmed": True,
            }
        )
        current = deployment.load(tmp_path, offer["digest"], offer["first"])
        if i:
            assert previous.digest == PINS[i - 1]
        if i == 2:
            assert current.capability.route("BNB-USDT-SWAP", offer["first"]) == "extrapolated"
            with pytest.raises(Rejected):
                previous.capability.route("BNB-USDT-SWAP", offer["first"])
            with pytest.raises(Rejected):
                replay_contract.deployment(raw, offer | {"targetPolicy": {}})
            for row in docs["inputs.json"]["vectors"].values():
                if row.get("extrapolate") is True:
                    with pytest.raises(Rejected):
                        historical.Replay(docs).predict(row | {"extrapolate": False})
        previous = current
    monkeypatch.setattr(
        replay_package.ModelSource,
        "_read",
        staticmethod(lambda *a, **k: pytest.fail("离线回退联网")),
    )
    old = manager.report()["deployment"]["previous"]
    manager.execute(
        {
            "op": "rollbackDeployment",
            "channel": "model",
            "digest": old["digest"],
            "target": old["commit"],
            "confirmed": True,
        }
    )
    assert manager.report()["deployment"]["installed"]["digest"] == PINS[1]
    assert current.digest == PINS[2]


def test_references_are_not_required_to_occupy_trading_pool():
    from types import SimpleNamespace

    from test_account import swap

    from autosali.demo_scan import unambiguous
    from autosali.demo_target_market import catalog

    target = T + 480 * MINUTE
    sym = SYMS[-1]
    rows = [
        swap(name.split("-")[0], instFamily=name[:-5], uly=name[:-5], listTime="1600000000000")
        for name in (sym, BTC, ETH)
    ]
    rows.extend([swap("ALT"), swap("ALT"), None])
    assert unambiguous(rows) == rows[:3]
    doc = {"received_ms": target - 30000, "code": "0", "data": rows}
    refs = SimpleNamespace(specs={sym: None}, demo_catalog=doc, public_catalog=doc)
    assert set(catalog(refs, target)[0]) == {BTC, ETH, sym}
    assert set(refs.specs) == {sym}
    doc["data"].append(rows[1])
    with pytest.raises(Rejected):
        catalog(refs, target)


def test_each_market_bar_requires_real_contract_units():
    from types import SimpleNamespace

    from autosali.demo_target_market import market_rows

    rows = [[str(T - MINUTE), "2", "3", "1", "2", "4", "0.04", "0.08", "1"]]
    feed = SimpleNamespace(account_clock=lambda: T, _get=lambda *_: rows)
    spec = {"instId": BTC, "ctVal": "0.01", "tickSz": "1", "lotSz": "1"}
    assert market_rows(feed, BTC, T, 1, spec)[0]["volume"] == 4
    for fault in [{"instId": ETH}, {"ctVal": "1"}, {"tickSz": "2"}, {"lotSz": "3"}]:
        with pytest.raises(Rejected):
            market_rows(feed, BTC, T, 1, spec | fault)
