"""仅合成行情与内存 HTTP，不使用任何账户或私有模型。"""

from dataclasses import asdict, replace
from decimal import Decimal as D

import pytest
import test_strategy_library as lib
from test_strategy_portfolio_v3 import five_channel

from autosali import demo_three_strategy as strategy
from autosali.settings import Rejected
from autosali.strategies import portfolio
from autosali.strategies.contract import FrozenStrategy, encode, sha
from autosali.strategies.portfolio import (
    EXIT_PRESETS,
    FIVE_PRESETS,
    INDEX_V4,
    PRESETS,
    check_v4,
    checked_entry,
)

pytestmark = pytest.mark.usefixtures("historical_strategy_client")


def exit_channel(git):
    five_channel(git)
    rules = (*lib.RULES, *PRESETS, *FIVE_PRESETS, *EXIT_PRESETS)
    payload = encode({"schema": INDEX_V4, "revision": 4, "entries": [r.entry() for r in rules]})
    assert sha(payload) == "093b91d8f87270ef0b088ce27f08cec9deb9bdbdaeab1e027fbefd96ab69a30e"
    git.record["commit"]["commit"]["message"] += "\nAutoSali-Strategies-V4-SHA256: " + sha(payload)
    base = lib.source._base(git.record["commit"]["sha"], exits=True)
    git.files[base + "/manifest.json"] = payload
    for r in rules:
        git.files[f"{base}/{r.id}/{r.version}.json"] = encode(asdict(r))
    return base


@pytest.mark.parametrize("index", range(4))
@pytest.mark.parametrize("sign", [1, -1])
def test_signed_exits(index, sign):
    rule, old = EXIT_PRESETS[index], FIVE_PRESETS[index]
    tp, sl = [(60, 30), (80, 40), (100, 50), (120, 60)][index]
    assert rule.id == old.id and (rule.takeProfitBps, rule.stopLossBps) == (tp, sl)
    frozen = FrozenStrategy(rule, 5)
    prev = FrozenStrategy(old, 5)
    p = D(old.longProbBps if sign > 0 else old.shortProbBps) / 10000
    for delta in (-1, 0, 1):
        ret = D(sign * (old.floorBps + delta))
        assert frozen.compare(p, ret) == prev.compare(p, ret)
    average = D("0.0023456")
    for bps, expected in (
        (tp, "strategy_profit"),
        (tp + 100, "strategy_profit"),
        (tp - D(".01"), None),
        (-sl, "strategy_stop"),
        (-sl - 100, "strategy_stop"),
        (-sl + D(".01"), None),
        (0, None),
    ):
        mark = average * (1 + D(sign) * bps / 10000)
        assert strategy.exit_signal(frozen, D(sign * 3), average, mark) == expected
        assert strategy.exit_signal(prev, D(sign * 3), average, mark) is None
    for net, price in [(D(0), average), (D(sign), D("NaN")), (D(sign), D(0))]:
        with pytest.raises(Rejected):
            strategy.exit_signal(frozen, net, average, price)
    row = dict(strategy.frozen_fields(frozen), experimentSha256=strategy.EXITS)
    assert strategy.from_fields(row) == frozen
    for wrong in [
        {"strategyStopLossBps": sl + 1},
        {"strategyTakeProfitBps": float(tp)},
        {"experimentSha256": strategy.FIVE},
    ]:
        with pytest.raises(Rejected):
            strategy.from_fields({**row, **wrong})
    with pytest.raises(Rejected):
        strategy.from_fields(dict(strategy.frozen_fields(prev), strategyStopLossBps=sl))


def test_channel_update_and_rollback(tmp_path, monkeypatch):
    git = lib.GitHub()
    monkeypatch.setattr(lib.source.httpx, "stream", git.stream)
    store = lib.StrategyLibrary(tmp_path)
    five_channel(git)
    old = FIVE_PRESETS[0]
    state = store.execute({"op": "check"})
    state = store.execute(lib.action("install", state, old))
    store.execute(lib.action("select", state, old))
    path = tmp_path / "strategies/library-v3.json"
    before = path.read_bytes()
    frozen = store.freeze(identity=FrozenStrategy(old, 5).identity, **lib.GATE)
    base = exit_channel(git)
    monkeypatch.setattr(portfolio, "APP", "0.5.27")
    state = store.execute({"op": "check"})
    assert len(state["rows"]) == 14 and state["selected"] == old.digest
    with pytest.raises(Rejected):
        store.execute(lib.action("install", state, EXIT_PRESETS[1]))
    monkeypatch.setattr(portfolio, "APP", "0.5.28")
    for rule in EXIT_PRESETS:
        state = store.execute(lib.action("install", state, rule))
        assert state["selected"] == old.digest
        state = store.execute(lib.action("select", state, rule))
        assert store.freeze(identity=FrozenStrategy(rule, 5).identity, **lib.GATE).rule == rule
        state = store.execute(lib.action("rollback", state, old))
    assert path.read_bytes() == before and frozen.rule == old and state["selected"] == old.digest
    index = lib.decode(git.files[base + "/manifest.json"])
    for bad in (
        replace(rule, stopLossBps=0),
        replace(rule, takeProfitBps=120.0),
        replace(rule, maxPositions=6),
        replace(rule, engine=old.engine),
    ):
        with pytest.raises(Rejected):
            checked_entry(bad.entry())
        with pytest.raises(Rejected):
            check_v4({**index, "entries": [*index["entries"][:-1], bad.entry()]})
    for i in [0, 5, 10, 13]:
        altered = lib.decode(encode(index))
        altered["entries"][i]["rule"]["command"] = "bad"
        with pytest.raises(Rejected):
            check_v4(altered)
    body = git.record["commit"]["commit"]
    body["message"] += "\n" + body["message"].splitlines()[-1]
    with pytest.raises(Rejected):
        store.execute({"op": "check"})
    assert store.execute({"op": "status"}) == state


def test_precision_and_late_mark(monkeypatch):
    from types import SimpleNamespace

    from autosali import demo_review

    plan = FrozenStrategy(EXIT_PRESETS[0], 1)
    assert strategy.exit_signal(plan, D(1), D(1), D("1.00599999999999999999999999999999")) is None
    assert strategy.exit_signal(plan, D(-1), D(1), D("1.00299999999999999999999999999999")) is None
    monkeypatch.setattr(demo_review.three, "now_ms", lambda: 180000)
    leg = {
        "holding": {
            "instId": "BTC-USDT-SWAP",
            "exitAt": 180000,
            "average": "100",
            "net": "2",
            "normal": "99",
        }
    }
    for mark, expected in [("100.6", "strategy_profit"), ("99.7", "strategy_stop"), ("99", "stop")]:
        api = SimpleNamespace(
            account_clock=demo_review.three.now_ms,
            review_market=lambda *_, mark=mark: (D(mark), 180000, 1, D(1), D(1), D(1))
        )
        code, _, events = demo_review.decision(
            api, {}, leg, plan, {"targetEnd": 180000}, [], True, None
        )
        assert code == expected and not events


@pytest.mark.parametrize(
    "fault", ["unsigned", "missing_v3", "altered", "truncated", "substitution", "extra_field"]
)
def test_v4_install_rejects_tampering(fault, tmp_path, monkeypatch):
    monkeypatch.setattr(portfolio, "APP", "0.5.28")
    git = lib.GitHub()
    monkeypatch.setattr(lib.source.httpx, "stream", git.stream)
    store = lib.StrategyLibrary(tmp_path)
    base = exit_channel(git)
    state = store.execute({"op": "check"})
    rule = EXIT_PRESETS[0]
    key = base + "/conservative/4.0.0.json"
    signed = git.record["commit"]["commit"]
    if fault == "unsigned":
        signed["verification"]["verified"] = False
    elif fault == "missing_v3":
        signed["message"] = "\n".join(x for x in signed["message"].splitlines() if "-V3-" not in x)
    elif fault == "altered":
        git.files[base + "/manifest.json"] += b" "
    elif fault == "truncated":
        git.files[key] = git.files[key][:-1]
    elif fault == "substitution":
        git.files[key] = git.files[base + "/aggressive/4.0.0.json"]
    else:
        obj = lib.decode(git.files[key])
        obj["command"] = "bad"
        git.files[key] = encode(obj)
    with pytest.raises(Rejected):
        store.execute(lib.action("install", state, rule))
    assert store.execute({"op": "status"}) == state
