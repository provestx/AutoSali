"""固定宿主隔离回放。替代签名来源的网络响应，保留原件检查。"""

from decimal import Decimal
from itertools import product

import pytest
from test_flow_source import Transport
from test_intent_abi import ROOT, SYMS, T, bars

from autosali.abi import mode_release as mr
from autosali.abi.flow_selection import Boundary
from autosali.abi.pair_review import Journal
from autosali.settings import Rejected
from autosali.strategies.contract import encode
from autosali.strategies.intent import Policy
from autosali.updates.payload import decode, sha


def parts(mode, m=1, w=1, s=1):
    h = mr.MODES[mode]
    data = decode((ROOT / "model-1.json").read_bytes())
    model = data["manifest"]
    model["defaultHorizonSeconds"] = h
    model["heads"][0]["horizonSeconds"] = h
    model["version"] = f"43.1.{m}"
    model["validUntilMs"] -= (m - 1) * 1000
    data["weights"]["900"]["returnBps"][1] += 100000 * (w - 1)
    data["vectors"]["900"]["expected"]["returnBps"] += 100000 * (w - 1)
    weights = {
        "version": f"3.1.{w}",
        "layout": sha(
            encode(
                [model[k] for k in ("id", "runtime", "heads", "native", "extrapolated", "universe")]
            )
        ),
        "validFromMs": model["validFromMs"],
        "validUntilMs": 1798761600000,
        "weights": {str(h): data["weights"]["900"]},
        "vectors": {str(h): data["vectors"]["900"]},
    }
    rule = decode((ROOT / "strategy-1.json").read_bytes())
    rule.update(
        engine="probability-mean.v1",
        horizons=list(mr.MODES.values()),
        version=f"9.0.{s}",
        id="shared",
        stopLossBps=29 + s,
    )
    return encode(model), encode(weights), Policy.parse(rule)


@pytest.mark.parametrize("mode", mr.MODES)
@pytest.mark.parametrize(("m", "w", "s"), list(product((1, 2), repeat=3)))
def test_swap(mode, m, w, s):
    model, weights, policy = parts(mode, m, w, s)
    loaded = mr.assemble(mode, model, weights, policy, 5)
    assert loaded.pins[2] == parts("3min", s=s)[2].digest
    r = loaded.start(mode, T, SYMS)
    for name in SYMS:
        prediction = loaded.predictor.predict(name, mr.MODES[mode], T, T - 2500, bars(name))
        r.register(name, prediction, T - 1000, {}, Decimal(10))
    assert len(r.decisions) == len(SYMS)
    occupied = set()
    for name in r.ranked():
        intent = r.decisions[name].intent
        if len(occupied) == 5:
            with pytest.raises(Rejected, match="席位"):
                r.consume(name, intent, T, occupied, verified=True, scope="offline")
        else:
            r.consume(name, intent, T, occupied, verified=True, scope="offline")
            occupied.add(name)
    assert len(occupied) == 5
    for wrong in mr.MODES.keys() - {mode}:
        with pytest.raises(Rejected):
            mr.assemble(wrong, model, weights, policy, 5)
        with pytest.raises(Rejected):
            mr.assemble(mode, model, parts(wrong)[1], policy, 5)
        with pytest.raises(Rejected):
            loaded.start(wrong, T, SYMS)


def signed_fixture(monkeypatch):
    client = Transport()
    monkeypatch.setattr(mr.flow_source, "_transport", lambda: client)
    a, w, policy = parts("15min")
    b = parts("15min", 2)[0]
    files = [a, b, w]
    rules = {
        "schema": "autosali.components.v1",
        "kind": "strategy",
        "revision": 1,
        "entries": [
            {
                "manifest": policy.entry()["rule"],
                "digest": policy.digest,
                "bytes": policy.entry()["bytes"],
            }
        ],
    }
    monkeypatch.setattr(mr.source, "check", lambda: {"components": {"index": rules}})

    def publish(revision, revoked):
        record = client.release().record
        doc = {
            "schema": mr.SCHEMA,
            "scope": "offline",
            "revision": revision,
            "revoked": revoked,
            "entries": {
                sha(raw): {
                    "mode": "15min",
                    "role": "weights" if raw == w else "model",
                    "version": decode(raw)["version"],
                }
                for raw in files
            },
        }
        blobs = [client.blob(sha(raw) + ".json", raw) for raw in files] + [
            client.blob("index.json", encode(doc))
        ]
        tree = client.tree("", [client.tree("releases", [client.tree("mode-v1", blobs)])])
        record["commit"].update(
            message=mr.LABEL + ": " + sha(encode(doc)), tree={"sha": tree["sha"]}
        )
        return record

    return publish, a, b, w, policy


def test_switch_and_revocation(tmp_path, monkeypatch):
    publish, a, b, w, policy = signed_fixture(monkeypatch)
    slots = mr.Slots(tmp_path / "slots")

    def boundary():
        return Boundary(0, None, True, Journal())

    def choose(g, model):
        if model is None:
            return slots.choose("15min", g, boundary, T, rollback=True)
        return slots.choose("15min", g, boundary, T, pins=(sha(model), sha(w), policy.digest))

    record = publish(1, [])
    x = choose(0, a)
    assert choose(1, b).pins[1:] == x.pins[1:]
    slots = mr.Slots(tmp_path / "slots")
    assert slots.resume("15min", 2, boundary, T).pins[0] == sha(b)
    assert slots.snapshot("15min")[0] == 2
    assert choose(2, None).pins == x.pins
    record["commit"]["verification"]["verified"] = False
    with pytest.raises(Rejected):
        choose(3, b)
    publish(2, [sha(b)])
    with pytest.raises(Rejected):
        choose(3, None)
    publish(1, [])
    with pytest.raises(Rejected):
        choose(3, b)
    assert slots.snapshot("15min")[0] == 3 and slots.snapshot("1d")[0] == 0


def test_legacy_only(monkeypatch):
    from autosali.control.mode_parts import catalog

    client = Transport()
    record = client.release().record
    monkeypatch.setattr(mr.flow_source, "_transport", lambda: client)
    for mode in mr.MODES:
        assert catalog(mode) == []
    record["commit"]["message"] += "\n" + mr.LABEL + ": " + "a" * 64
    with pytest.raises(Rejected, match="签名目录"):
        catalog("3min")
