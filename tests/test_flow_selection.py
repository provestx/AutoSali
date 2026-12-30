"""隔离选择测试。独立来源校验由 test_flow_source 覆盖。"""

from types import SimpleNamespace as NS

import pytest

from autosali.abi import flow_selection as api
from autosali.abi.pair_review import Journal
from autosali.settings import Rejected
from autosali.strategies.contract import encode


def test_commit_swap_session_race_and_manual_rollback(monkeypatch):
    current = api.Selection()
    boundary = api.Boundary(1, None, True, Journal())
    head = "0.2.2"
    revocations = []

    hooks = [lambda: None]

    def source(version, *, observe):
        observe(encode({"version": head, "revision": 1, "revoked": revocations}))
        return NS(
            current_manifest=encode({"version": head, "revision": 1, "revoked": revocations}),
            manifest=version,
            read=None,
            commit=version,
            confirm=hooks[0],
        )

    def read(version, _fetch):
        return NS(
            entries=({"artifactSha256": "model-" + version},),
            digest=version,
            binding=NS(valid=lambda t: t == 1, digests=(version,)),
        )

    monkeypatch.setattr(api.flow_source, "source", source)
    monkeypatch.setattr(api.demo_flow, "inspect", read)
    monkeypatch.setattr(api.demo_flow, "operators", lambda k: None)

    def select(v, rollback=False):
        current.choose(
            version=v,
            expected=current.snapshot()[0],
            boundary=lambda: boundary,
            kernel=None,
            target_ms=1,
            rollback=rollback,
        )

    select(head)
    one = current.snapshot()[0]
    head = "0.2.3"

    def change():
        nonlocal boundary
        boundary = api.Boundary(2, "running", True, Journal())

    hooks[0] = change
    with pytest.raises(Rejected):
        select(head)
    assert current.snapshot()[0] == one
    boundary = api.Boundary(3, None, True, Journal())
    hooks[0] = lambda: None
    select(head)
    assert current.snapshot()[1] == one
    select("0.2.2", True)
    assert current.snapshot()[0] == one
    select(head)
    revocations.append("model-0.2.2")
    with pytest.raises(Rejected):
        select("0.2.2", True)
    assert current.snapshot()[0].version == head
    revocations.clear()
    with pytest.raises(Rejected):
        select("0.2.2", True)
    assert current.snapshot()[0].version == head
