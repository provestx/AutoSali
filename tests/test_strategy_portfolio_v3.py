from dataclasses import asdict, replace
from decimal import Decimal as D

import pytest
import test_strategy_library as lib
from test_strategy_portfolio_v2 import signed_channel

from autosali.settings import Rejected
from autosali.strategies.portfolio import FIVE_PRESETS, INDEX_V3, PRESETS, checked_entry

pytestmark = pytest.mark.usefixtures("historical_strategy_client")


def five_channel(git):
    signed_channel(git, 3)
    payload = lib.encode(
        {
            "schema": INDEX_V3,
            "revision": 3,
            "entries": [r.entry() for r in (*lib.RULES, *PRESETS, *FIVE_PRESETS)],
        }
    )
    git.record["commit"]["commit"]["message"] += "\nAutoSali-Strategies-V3-SHA256: " + lib.sha(
        payload
    )
    base = lib.source._base(git.record["commit"]["sha"], five=True)
    git.files[base + "/manifest.json"] = payload
    for r in FIVE_PRESETS:
        git.files[f"{base}/{r.id}/{r.version}.json"] = lib.encode(asdict(r))
    return base


def test_five_channel_and_limits(tmp_path, monkeypatch):
    git = lib.GitHub()
    monkeypatch.setattr(lib.source.httpx, "stream", git.stream)
    store = lib.StrategyLibrary(tmp_path)
    signed_channel(git)
    store.execute({"op": "check"})
    path = tmp_path / "strategies/library-v2.json"
    previous = path.read_bytes()
    base = five_channel(git)
    state = store.execute({"op": "check"})
    assert len(state["rows"]) == 10
    for rule in FIVE_PRESETS:
        state = store.execute(lib.action("install", state, rule))
        state = store.execute(lib.action("select", state, rule))
        for n in range(1, 6):
            plan = lib.FrozenStrategy(rule, n)
            assert store.freeze(identity=plan.identity, **lib.GATE) == plan
        for n in (6, False, 0, 2.5):
            with pytest.raises(Rejected):
                lib.FrozenStrategy(rule, n)
        for p, sign, signal in ((rule.longProbBps, 1, "long"), (rule.shortProbBps, -1, "short")):
            assert plan.compare(D(p) / 10000, D(sign) * (rule.floorBps + 1))[0] == signal
            assert plan.compare(D(p) / 10000, D(sign) * rule.floorBps)[0] == "flat"
            assert plan.compare(D(p - sign) / 10000, D(sign) * 100)[0] == "flat"
        for invalid in (
            replace(rule, longProbBps=5000),
            replace(rule, maxPositions=6),
            replace(rule, version="2.0.0"),
        ):
            with pytest.raises(Rejected):
                checked_entry(invalid.entry())
    assert path.read_bytes() == previous
    git.files[base + "/manifest.json"] += b" "
    with pytest.raises(Rejected):
        store.execute({"op": "check"})
    git.record["commit"]["commit"]["verification"]["verified"] = False
    with pytest.raises(Rejected):
        store.execute({"op": "check"})
    assert store.freeze(identity=plan.identity, **lib.GATE) == plan
