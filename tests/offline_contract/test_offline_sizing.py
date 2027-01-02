"""仅合成数据。无目录原件、账号、签发或下单通道。"""

from dataclasses import asdict, replace
from decimal import Decimal as D

import pytest

from autosali.abi.explore import fixed_limits
from autosali.abi.pair_review import Inventory, Journal, Leg, Limits, Quote, Ticket
from autosali.risk.portfolio import Exposure
from autosali.settings import Rejected
from autosali.strategies.contract import encode, sha

from .offline_sizing import (
    VERSION,
    Budget,
    Capability,
    Consent,
    Evidence,
    Snapshot,
    ceiling,
    negotiate,
    plan_digest,
)

T = 1801440000000
A, B = "AAA-USDT-SWAP", "BBB-USDT-SWAP"
L = Limits(5, 500, 2000, 5000, 900000)
BASE = Budget(L, (1, 2, 3), 4, 60)
M = Capability(VERSION, "model", "a" * 64, T, T + 1800000, BASE)
S = replace(M, role="strategy", parent="b" * 64)
U = Consent(M.digest(), S.digest(), T, BASE)
PIN = sha(encode(asdict(U)))
J = Journal()
Q = Quote(A, *map(D, ["1", ".1", ".1", ".01", "100", "99.99", "100.01", "100", "100", "5", "5"]), T)
I = Inventory((), (), frozenset([A]), D(10000), D(9000), T, True, True, True)
F = Snapshot(T, I, Q, 1, D(20), D(5000), ())
E = Evidence(
    PIN, sha(J.checkpoint()), T, A, 1, 400, 500, *map(D, ["10", "20", "55", "50", "1", "60", "120"])
)


def check(e=E, initial=F, j=J, *, pin=None, **kw):
    return ceiling(
        M,
        S,
        U,
        j,
        e,
        initial,
        consent_pin=PIN,
        revoked=frozenset(),
        plan_pin=pin or plan_digest(e, initial),
        **kw,
    )


def test_intersection():
    model = replace(
        M, budget=replace(BASE, limits=replace(L, gross_bps=400, leg_bps=80), levels=(1, 3))
    )
    strategy = replace(S, budget=replace(BASE, entry_risk_bps=2, levels=(1, 2)))
    user = Consent(
        model.digest(),
        strategy.digest(),
        T,
        replace(BASE, limits=replace(L, seats=3), deficit_bps=12),
    )
    w = negotiate(model, strategy, user, consent_pin=sha(encode(asdict(user))), revoked=frozenset())
    assert w.budget == Budget(Limits(3, 80, 400, 5000, 900000), (1,), 2, 12)
    from types import SimpleNamespace

    assert not fixed_limits([1, 3], 400, SimpleNamespace(perSymbolBps=500), 2000, 60)


@pytest.mark.parametrize(
    "kind",
    [
        "missing",
        "role",
        "version",
        "expired",
        "revoked",
        "increase",
        "mixed",
        "levels",
        "budget",
        "tamper",
        "bool",
        "cross",
    ],
)
def test_reject(kind):
    m, s, u = M, S, U
    if kind == "missing":
        s = None
    if kind == "role":
        s = M
    if kind == "version":
        s = replace(s, version="okx-demo.explore.v1")
    if kind == "expired":
        s = replace(s, until=T + 900000)
    if kind == "increase":
        s = replace(s, budget=replace(BASE, limits=replace(L, allow_increase=True)))
    if kind == "mixed":
        s = replace(s, budget=replace(BASE, levels=(2, 1)))
    if kind == "levels":
        m = replace(m, budget=replace(BASE, levels=(1,)))
        s = replace(s, budget=replace(BASE, levels=(3,)))
    if kind == "budget":
        u = replace(u, budget=None)
    if kind == "bool":
        u = replace(u, budget=replace(BASE, entry_risk_bps=True))
    if kind == "cross":
        u = replace(u, target=T + 1)
    if s is not None:
        u = replace(u, model_pin=m.digest(), strategy_pin=s.digest())
    pin = sha(encode(asdict(u)))
    if kind == "tamper":
        u = replace(u, budget=replace(BASE, deficit_bps=61))
    with pytest.raises(Rejected):
        negotiate(
            m, s, u, consent_pin=pin, revoked=frozenset([M.parent] if kind == "revoked" else [])
        )


@pytest.mark.parametrize("side", [1, -1])
def test_only_shrink(side):
    e = replace(E, side=side)
    size = check(e)
    assert size > 0 and size == check(e, replace(F, existing=3))
    assert size * Q.side(side)[2] <= 500
    assert check(replace(e, symbol_bps=120)) < size
    assert check(replace(e, correlation_factor=D(2))) < size
    assert check(e, reprice=replace(F, cost_bps=D(70))) < size
    assert check(e, reprice=replace(F, cost_bps=D(81))) == 0
    assert check(e, replace(F, capacity=D(100)), reprice=F) <= 1
    q = replace(Q, mark=D(120), ask=D("120.01"), bid=D("119.99"))
    qty = check(e, reprice=replace(F, quote=q))
    assert 0 < qty <= size and qty * q.side(side)[2] <= size * Q.side(side)[2]
    # 最小手名义 500，100 bp 风险将消耗 5 bp 权益。不得向上补成一手。
    q = replace(Q, minimum=D(5), lot=D(5))
    assert check(replace(e, tail_bps=D(100)), replace(F, quote=q)) == 0


def test_reject_wrong_evidence():
    for change in [
        {"target": T + 900000},
        {"journal_pin": "c" * 64},
        {"window_pin": "f" * 64},
        {"correlation_factor": D(".9")},
        {"side": True},
        {"symbol": B},
        {"requested": D("NaN")},
    ]:
        with pytest.raises(Rejected):
            check(replace(E, **change))
    for updated in [
        replace(F, existing=3),
        replace(F, now=T + 5000),
        replace(F, account=replace(I, risk_known=False)),
        replace(F, quote=replace(Q, lot=D(".01"))),
    ]:
        with pytest.raises(Rejected):
            check(reprice=updated)
    with pytest.raises(Rejected):
        check(replace(E, requested=D(11)), pin=plan_digest(E, F))


def test_pending_and_partial():
    ticket = Ticket(Leg(B, B, D(2)), D(1), "cycle", T, False, T)
    j = Journal(tickets=(ticket,))
    for state in [
        j,
        j.acknowledge(ticket.key, sequence=1, status="partial", filled=D(1), ack_ms=T + 1),
    ]:
        with pytest.raises(Rejected):
            check(replace(E, journal_pin=sha(state.checkpoint())), j=state)
        assert state.pending


def test_combined_risk():
    j = Journal((Leg(B, B, D(1)),))
    inv = replace(I, positions=j.positions, protected=j.positions)
    held = Exposure(*map(D, [1, 2, 1970, 1970]))
    f = replace(F, account=inv, held=((B, held),))
    e = replace(E, journal_pin=sha(j.checkpoint()))
    assert 0 < check(e, f, j) * Q.side(1)[2] <= 30
    with pytest.raises(Rejected):
        check(e, replace(f, held=()), j)
    with pytest.raises(Rejected):
        check(e, replace(f, held=((B, replace(held, normal=D(51))),)), j)
    with pytest.raises(Rejected):
        check(e, replace(f, account=replace(inv, protected=())), j)
