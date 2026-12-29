from dataclasses import replace

import pytest
from test_strategy_library import RULES

from autosali.settings import Rejected
from autosali.strategies.contract import Rule, catalog
from autosali.strategies.portfolio import INDEX_V2, PRESETS, Selection, check_v2

pytestmark = pytest.mark.usefixtures("historical_strategy_client")


def test_separate_strategy_versions():
    index = {"schema": INDEX_V2, "revision": 2, "entries": [r.entry() for r in (*RULES, *PRESETS)]}
    assert len(check_v2(index)) == 6
    with pytest.raises(Rejected):
        catalog(index)
    for old, new in zip(RULES, PRESETS, strict=True):
        assert old.id == new.id and old.digest != new.digest
        assert old.longPercent == new.longPercent and old.floorBps == new.floorBps
        assert Rule.checked(old.entry()).maxPositions == 1
        with pytest.raises(Rejected):
            Selection(old, 3)
        with pytest.raises(Rejected):
            Rule.checked(new.entry())
        for limit in (1, 2, 3):
            assert Selection(new, limit).positions == limit
        for limit in (0, False, True, 4, "2", 2.0):
            with pytest.raises(Rejected):
                Selection(new, limit)
    for bad in (
        replace(new, floorBps=False),
        replace(new, maxPositions=4),
        replace(new, shortPercent=46),
        replace(new, minApp="0.5.11"),
    ):
        with pytest.raises(Rejected):
            check_v2({**index, "entries": [*index["entries"][:-1], bad.entry()]})


def signed_channel(git, revision=2):
    from dataclasses import asdict

    from test_strategy_library import encode, sha, source

    git.release(RULES, revision)
    payload = encode(
        {
            "schema": INDEX_V2,
            "revision": revision,
            "entries": [r.entry() for r in (*RULES, *PRESETS)],
        }
    )
    git.record["commit"]["commit"]["message"] += "\nAutoSali-Strategies-V2-SHA256: " + sha(payload)
    base = source._base(git.record["commit"]["sha"], multi=True)
    git.files[base + "/manifest.json"] = payload
    for r in PRESETS:
        git.files[f"{base}/{r.id}/{r.version}.json"] = encode(asdict(r))
    return base


def test_signed_upgrade_and_hot_refresh(tmp_path, monkeypatch):
    import test_strategy_library as lib

    git = lib.GitHub()
    monkeypatch.setattr(lib.source.httpx, "stream", git.stream)
    store = lib.StrategyLibrary(tmp_path)
    first = store.execute({"op": "check"})
    old = store.execute(lib.action("install", first, lib.EXPLORE))
    store.execute(lib.action("select", old, lib.EXPLORE))
    prior = (tmp_path / "strategies/library.json").read_bytes()
    signed_channel(git)
    fresh = store.execute({"op": "check"})
    assert len(fresh["rows"]) == 6 and fresh["selected"] == lib.EXPLORE.digest
    with pytest.raises(Rejected):
        store.freeze(
            identity={**lib.FrozenStrategy(lib.EXPLORE).identity, "strategyLimit": 3}, **lib.GATE
        )
    for rule in PRESETS:
        with pytest.raises(Rejected):
            store.freeze(identity=lib.FrozenStrategy(rule, 1).identity, **lib.GATE)
        fresh = store.execute(lib.action("install", fresh, rule))
        fresh = store.execute(lib.action("select", fresh, rule))
        for limit in (1, 2, 3):
            chosen = lib.FrozenStrategy(rule, limit)
            assert store.freeze(identity=chosen.identity, **lib.GATE) == chosen
        with pytest.raises(Rejected):
            store.freeze(
                identity={k: v for k, v in chosen.identity.items() if k != "strategyLimit"},
                **lib.GATE,
            )
    signed_channel(git, 3)
    refreshed = store.execute({"op": "check"})
    store.execute(lib.action("rollback", refreshed, PRESETS[1]))
    assert chosen.rule == PRESETS[2] and chosen.positions == 3
    assert (tmp_path / "strategies/library.json").read_bytes() == prior


@pytest.mark.parametrize(
    "failure", ["unsigned", "wrong_pin", "duplicate", "substitution", "damaged", "wrong_engine"]
)
def test_invalid_portfolio_publication(tmp_path, monkeypatch, failure):
    import test_strategy_library as lib

    git = lib.GitHub()
    monkeypatch.setattr(lib.source.httpx, "stream", git.stream)
    base = signed_channel(git)
    body = git.record["commit"]["commit"]
    store = lib.StrategyLibrary(tmp_path)
    if failure == "unsigned":
        body["verification"]["verified"] = False
    elif failure == "duplicate":
        body["message"] += "\n" + body["message"].splitlines()[-1]
    elif failure == "wrong_pin":
        git.files[base + "/manifest.json"] += b" "
    elif failure == "wrong_engine":
        data = git.files[base + "/manifest.json"].replace(b"direction.3m.v2", b"direction.3m.v1")
        git.files[base + "/manifest.json"] = data
        body["message"] = body["message"][:-64] + lib.sha(data)
    else:
        state = store.execute({"op": "check"})
        path = base + "/explore/2.0.0.json"
        git.files[path] = (
            git.files[base + "/balanced/2.0.0.json"]
            if failure == "substitution"
            else git.files[path][:-1]
        )
        with pytest.raises(Rejected):
            store.execute(lib.action("install", state, PRESETS[2]))
        assert state == store.execute({"op": "status"})
        return
    with pytest.raises(Rejected):
        store.execute({"op": "check"})
