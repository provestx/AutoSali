"""隔离会话链。替代已安装模型与预测录入，真实组装 96 格并检查本地风险和保护。"""

from decimal import Decimal
from types import SimpleNamespace as NS

import pytest
from test_local_risk import NOW, PIN, T, _check, _records, policy

from autosali.abi import flow_install, flow_receipts, flow_runtime
from autosali.abi.flow_history import Baseline
from autosali.abi.flow_receipts import ReceiptStore, _wire
from autosali.abi.flow_session import PairSession
from autosali.abi.pair_review import Inventory, Journal, Limits
from autosali.abi.replay_window import Window
from autosali.settings import Rejected
from autosali.strategies.contract import encode
from autosali.updates.payload import sha


def test_history_chain(tmp_path, monkeypatch):
    material = NS(binding=object(), digest=PIN, first_replay_ms=0, drift=policy())
    window = Window(T, (), (), (), (), (), (), PIN)
    group = NS(receipt=NS(received_ms=NOW, uncertainty_ms=0))
    monkeypatch.setattr(flow_install, "installed", lambda **kw: material)
    monkeypatch.setattr(flow_install, "kernel", object)
    monkeypatch.setattr(flow_runtime, "_observe", lambda *a, **kw: (window, (), (group,)))
    monkeypatch.setattr(flow_runtime, "_advance", lambda *a: ((), b"next"))
    monkeypatch.setattr(ReceiptStore, "record", lambda self, t: PIN)
    monkeypatch.setattr(ReceiptStore, "_profile", lambda self, t: PIN)
    for mod in (flow_runtime, flow_receipts):
        monkeypatch.setattr(mod, "risk_key", lambda *a: PIN)
    now = NOW

    def clock():
        nonlocal now
        now += 1
        return now, 0

    def evaluate(*args, observed):
        risk = _check(args[7], clock=clock)
        assert len(risk.anchors.history_slots) == 96 and risk.samples == 192
        return NS(target_ms=T, next_state=observed[-1])

    monkeypatch.setattr(flow_runtime, "_evaluate", evaluate)
    pair = PairSession(
        version="test",
        manifest=PIN,
        clock=clock,
        archive=tmp_path,
        roster=None,
        labels=None,
        historical=True,
    )
    packet = {"target_ms": T}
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
        history[t] = Baseline(t, PIN, r, d, None, sha(_wire([t, PIN, sha(r), sha(d), None])))
    proof = {"expected_history": sha(b"history"), "expected_keys": PIN}
    pin = pair.record(packet, **proof)
    state = b"{}"
    prior = sha(state)
    assert pair.advance(T, pin, state, prior) == b"next"
    journal = Journal()

    def issue(**kwargs):
        return pair.issue(
            journal, packet, prior=state, prior_pin=prior, expected={}, recorded_pin=pin, **kwargs
        )

    with pytest.raises(Rejected, match="来源变化"):
        issue(history=history, expected_history=PIN, expected_keys=PIN)
    with pytest.raises(Rejected, match="少格"):
        issue(history={}, **proof)
    assert issue(history=history, **proof) == (pin, b"next")
    now = T
    inventory = Inventory((), (), frozenset(), Decimal(10), Decimal(10), T, True, True, False)
    decision = pair.decide(
        journal=journal,
        inventory=inventory,
        quotes=(),
        limits=Limits(5, 10, 50, 1000, 900000),
        additional_bps={},
    )
    assert pair.published is None and not decision.changes
