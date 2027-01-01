"""仅在显式指定的隔离目录中用实际算子、权重、策略做合成回归。"""

import os
from decimal import Decimal
from pathlib import Path

import pytest
from test_local_risk import NOW, PIN, T, _records

from autosali.abi import demo_flow, flow_install, flow_runtime
from autosali.abi.flow_history import Baseline
from autosali.abi.flow_receipts import Roster, _wire
from autosali.abi.flow_session import PairSession
from autosali.abi.pair_review import Inventory, Journal, Limits
from autosali.abi.replay_window import Window
from autosali.settings import Rejected
from autosali.strategies.contract import encode
from autosali.updates.payload import decode, sha


def test_history_chain(tmp_path, monkeypatch):
    if not os.getenv("FLOW_REPLAY_INPUTS"):
        pytest.skip("需要隔离的发行件及已固定算子")
    root = Path(os.environ["FLOW_REPLAY_INPUTS"])
    release = root / "release"
    material = demo_flow.inspect(
        (release / "manifest.json").read_bytes(),
        lambda pin: (release / (pin + ".bin")).read_bytes(),
        strategy_raw=encode(decode((root / "strategy.json").read_bytes())["intent"]),
    )
    names = ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP", "XRP-USDT-SWAP")
    opens = tuple(range(T - 2866 * 60000, T - 60000, 60000))
    values = tuple(
        tuple(
            (100.0, 102.0, 98.0, 100.0 + ((i + j) % 7) / 100, 100.0, 200000.0, 1.0)
            for i in range(len(opens))
        )
        for j in range(4)
    )
    events = tuple((T - 3600000, k, "1", T - 3000000, T - 3000000, 0) for k in names)
    window = Window(T, names, names, (), opens, values, events, PIN)
    monkeypatch.setattr(flow_install, "directory", lambda: root / "operators")
    monkeypatch.setattr(flow_install, "installed", lambda **kw: material)
    monkeypatch.setattr(flow_runtime, "prepare", lambda *a, **kw: window)
    now = NOW

    def clock():
        nonlocal now
        now += 1
        return now, 0

    pair = PairSession(
        version="test",
        manifest=PIN,
        clock=clock,
        archive=tmp_path,
        roster=lambda t: Roster(t, PIN, names, T - 15000, 0, False),
        labels=None,
        historical=True,
    )
    packet = {
        "target_ms": T,
        "issued_ms": NOW,
        "ready_ms": T - 15000,
        "received_ms": T - 20000,
        "uncertainty_ms": 0,
    }
    history = {}
    for roster, row in zip(*_records(T), strict=True):
        t = row["targetMs"]
        row["history"] = {
            "schema": "autosali.public-replay.v1",
            "inputSha256": PIN,
            "cutoffMs": t - 60000,
            "computedUpperMs": NOW - 10,
        }
        r, d = encode(roster), encode(row)
        history[t] = Baseline(
            t, material.digest, r, d, None, sha(_wire([t, material.digest, sha(r), sha(d), None]))
        )
    proof = {"expected_history": sha(b"history"), "expected_keys": PIN}
    pin = pair.record(packet, **proof)
    prefix = [[T // 60000 - 15 * i, dict.fromkeys(names, 2000000)] for i in range(95, 0, -1)]
    state = pair.warm(T, prefix, history_pin=pair.kernel.marks.digest(prefix))
    prior = sha(state)
    advanced = pair.advance(T, pin, state, prior)
    journal = Journal()

    def issue(**kwargs):
        return pair.issue(
            journal, packet, prior=state, prior_pin=prior, expected={}, recorded_pin=pin, **kwargs
        )

    with pytest.raises(Rejected, match="来源变化"):
        issue(history=history, expected_history=PIN, expected_keys=PIN)
    with pytest.raises(Rejected, match="少格"):
        issue(history={}, **proof)
    assert issue(history=history, **proof) == (pin, advanced)
    assert pair.published.risk.samples == 192
    now = T
    inventory = Inventory((), (), frozenset(), Decimal(10), Decimal(10), T, True, True, True)
    decision = pair.decide(
        journal=journal,
        inventory=inventory,
        quotes=(),
        limits=Limits(5, 10, 50, 1000, 900000),
        additional_bps=dict.fromkeys(names, Decimal(1)),
    )
    assert decision.action == "FLAT" and decision.reason == "无合格配对"
    assert pair.published is None and not decision.changes
