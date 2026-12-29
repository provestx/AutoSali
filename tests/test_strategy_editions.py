"""AutoSali 0.6 双代选择。只使用合成的签名、目录与内存 HTTP。"""

from dataclasses import replace

import pytest
import test_strategy_library as lib
from test_strategy_portfolio_v3 import five_channel
from test_strategy_portfolio_v4 import exit_channel

from autosali.demo_three_strategy import from_fields, frozen_fields
from autosali.settings import Rejected
from autosali.strategies import contract, library, portfolio
from autosali.strategies.contract import BASELINE, FrozenStrategy
from autosali.strategies.portfolio import (
    CURRENT,
    EXIT_PRESETS,
    FIVE_PRESETS,
    PRESETS,
    PREVIOUS,
    checked_entry,
)


def test_two_editions_and_no_implicit_authority(tmp_path, monkeypatch):
    git = lib.GitHub()
    monkeypatch.setattr(lib.source.httpx, "stream", git.stream)
    store = library.StrategyLibrary(tmp_path)
    assert store.execute({"op": "status"})["rows"] == [] and not git.calls
    assert store.execute({"op": "check"})["rows"] == []
    five_channel(git)
    assert len(store.execute({"op": "check"})["rows"]) == 4
    exit_channel(git)
    state = store.execute({"op": "check"})
    assert [r["rule"]["version"] for r in state["rows"]] == ["0.4.0"] * 4 + ["0.3.0"] * 4
    assert all(r["compatible"] and not r["installed"] for r in state["rows"])
    for old in (BASELINE, *PRESETS, *FIVE_PRESETS, *EXIT_PRESETS):
        assert not old.compatible
        for op in ("install", "select", "rollback"):
            with pytest.raises(Rejected):
                store.execute(lib.action(op, state, old))
    for plan in (*CURRENT, *PREVIOUS):
        previous = state
        state = store.execute(lib.action("install", state, plan))
        assert state["selected"] == previous["selected"]
        identity = FrozenStrategy(plan, 3).identity
        with pytest.raises(Rejected):
            store.freeze(identity=identity, **lib.GATE)
        with pytest.raises(Rejected):
            store.execute(lib.action("select", previous, plan))
        state = store.execute(lib.action("select", state, plan))
        frozen = store.freeze(identity=identity, **lib.GATE)
        assert frozen.rule == checked_entry(plan.entry()) == plan
        data = contract.encode(plan.entry()["rule"])
        contract.verify_pack(data, plan)
        with pytest.raises(Rejected):
            contract.verify_content(data, plan)
        assert from_fields(frozen_fields(frozen)) == frozen
        with pytest.raises(Rejected):
            checked_entry(replace(plan, longProbBps=5001).entry())
        with pytest.raises(Rejected):
            checked_entry(plan.entry(), signed=True)
    state = store.execute(lib.action("rollback", state, PREVIOUS[2]))
    assert state["selected"] == PREVIOUS[2].digest
    assert store.execute({"op": "status"}) == state
    assert (tmp_path / "strategies" / library.PROFILE_FILE).stat().st_mode & 0o777 == 0o600


def test_upgrade_preserves_original_files_and_checks_signed_source(tmp_path, monkeypatch):
    git = lib.GitHub()
    base = exit_channel(git)
    monkeypatch.setattr(lib.source.httpx, "stream", git.stream)
    store = library.StrategyLibrary(tmp_path)
    with monkeypatch.context() as old:
        for module in (contract, library, portfolio):
            old.setattr(module, "APP", "0.5.35")
        state = store.execute({"op": "check"})
        state = store.execute(lib.action("install", state, EXIT_PRESETS[0]))
        state = store.execute(lib.action("select", state, EXIT_PRESETS[0]))
        original = store.freeze(identity=FrozenStrategy(EXIT_PRESETS[0], 2).identity, **lib.GATE)
    path = tmp_path / "strategies" / library.EXIT_FILE
    before = path.read_bytes()
    modern = store.execute({"op": "status"})
    assert len(modern["rows"]) == 8 and modern["selected"] is None
    assert from_fields(frozen_fields(original)) == original
    with pytest.raises(Rejected):
        store.freeze(identity=original.identity, **lib.GATE)
    key = base + "/conservative/4.0.0.json"
    good = git.files[key]
    git.files[key] = good + b" "
    with pytest.raises(Rejected):
        store.execute(lib.action("install", modern, CURRENT[0]))
    assert store.execute({"op": "status"}) == modern
    git.files[key] = good
    updated = store.execute(lib.action("install", modern, CURRENT[0]))
    assert updated["rows"][0]["sourceDigest"] == EXIT_PRESETS[0].digest
    assert path.read_bytes() == before


def test_old_baseline_cannot_be_resumed_as_new_authorization(tmp_path):
    original = FrozenStrategy(BASELINE).identity
    gate = dict(lib.GATE, view=dict(lib.GATE["view"], startedAt=10, threeMinute=True))
    with pytest.raises(Rejected):
        library.StrategyLibrary(tmp_path).freeze(
            identity=original, resume_record={"startedAt": 10, "strategy": original}, **gate
        )
