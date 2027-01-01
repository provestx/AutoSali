"""离线持仓动作与宿主保护核对。"""

from dataclasses import replace
from decimal import Decimal as D

import pytest
import test_explore_host as venue

from autosali.abi.position_review import REVIEW, Binding, Mode, Review, action, decide
from autosali.settings import Rejected

exchange, clock, market, venues, host = (
    venue.exchange,
    venue.clock,
    venue.market,
    venue.venues,
    venue.host,
)
TARGET = REVIEW.step
B = Binding("session", "a" * 64, "BTC-USDT-SWAP", "pos", TARGET, 10)
NEEDS = {
    "fixedActiveExit": False,
    "independentProtection": True,
    "reviewSeconds": REVIEW.seconds,
    "actions": ["hold", "reduce", "exit"],
}
LEVELS = {"neverLoosen": True, "normalBps": 100, "backupBps": 200, "minLiquidationBufferBps": 200}
MODE = Mode.negotiate(NEEDS, LEVELS, supported=True)
RULE = Review.parse(venue.PROFILE)
SIGNALS = {
    "aligned": D(1),
    "strong": False,
    "streak": 0,
    "reverse_net": D(0),
    "alternative_net": None,
    "exit_cost": D(10),
}


def run(mark="100", side=1, mode=MODE, payload=None, **kwargs):
    guard = mode.levels(side, D(100), D(".01"), D(".11" if side == 1 else "198"))
    args = {
        "now": TARGET,
        "pending": False,
        "covered": True,
        "expected": B,
        "until": TARGET * 3,
        "review": RULE,
        "signals": SIGNALS,
    }
    return decide(
        B,
        guard,
        D(mark),
        payload={"action": "hold"} if payload is None else payload,
        **(args | kwargs),
    )


@pytest.mark.parametrize(
    "mark,side,expected",
    [
        ("99.4", 1, "hold"),
        ("101.2", 1, "hold"),
        ("99", 1, "guard"),
        ("98", 1, "backup"),
        (".1", 1, "buffer"),
        ("101", -1, "guard"),
        ("102", -1, "backup"),
    ],
)
def test_priority(mark, side, expected):
    assert run(mark, side).reason == expected


def test_no_downgrade():
    for needs, supported in [
        (NEEDS, False),
        (NEEDS | {"independentProtection": False}, True),
        (NEEDS | {"fixedActiveExit": True}, True),
    ]:
        with pytest.raises(Rejected):
            Mode.negotiate(needs, LEVELS, supported=supported)
    first = MODE.levels(1, D(100), D(".3"), D(1))
    assert first.normal == D(99) and first.backup == D("98.1")
    with pytest.raises(Rejected):
        MODE.levels(1, D(99), D(".3"), D(1), prior=first)
    with pytest.raises(Rejected):
        MODE.levels(-1, D(100), D(".01"), D(103))
    assert run(pending=True).reason == "wait"
    assert run("99", pending=True).reason == "guard"
    assert run(covered=False).reason == "unprotected"
    assert run("98", payload={"action": "reduce", "reduceLots": 3}).reason == "backup"
    assert run(now=60000).reason == "wait"
    for bad in [
        replace(B, position="other"),
        replace(B, lots=9),
        replace(B, session="old"),
        replace(B, target=2 * TARGET),
    ]:
        with pytest.raises(Rejected):
            run(expected=bad)
    with pytest.raises(Rejected):
        run(now=2 * TARGET)
    assert run(signals=SIGNALS | {"aligned": D(-1)}).reason == "hold"
    assert run(signals=SIGNALS | {"aligned": D(-1), "streak": 1}).reason == "exit"


def test_payload():
    for name in ("hold", "exit"):
        assert action({"action": name}) == name
    assert action({"action": "reduce", "reduceLots": 1}) == "reduce"
    for bad in (
        [{"action": n, "reduceLots": 1} for n in ("hold", "exit")]
        + [{"action": "reduce", "reduceLots": n} for n in (0, -1, 0.5, True, "1", None)]
        + [{"action": "open"}, {"action": "hold", "disableProtection": True}, {"action": "reduce"}]
    ):
        with pytest.raises(Rejected):
            action(bad)


def test_receipts():
    for q in (0, 10, 11):
        with pytest.raises(Rejected):
            run(payload={"action": "reduce", "reduceLots": q})
    r = run(payload={"action": "reduce", "reduceLots": 3}).reduction
    r = r.receipt(B, "a", 1)
    assert r.remaining == 9 and r.occupied and r.receipt(B, "a", 1) == r
    with pytest.raises(Rejected):
        r.receipt(B, "a", 2)
    with pytest.raises(Rejected):
        r.receipt(B, "b", 3)
    r = r.receipt(B, "b", 0).receipt(B, "c", 2)
    assert r.remaining == 7 and r.occupied
    with pytest.raises(Rejected):
        r.reconcile(terminal=True, remaining=7, protected=10)
    assert r.reconcile(terminal=True, remaining=7, protected=7).occupied
    done = run(payload={"action": "exit"}).reduction.receipt(B, "f", 10)
    assert done.occupied and not done.reconcile(terminal=True, remaining=0, protected=0).occupied


@pytest.mark.postgres
def test_preview_existing_book(host, clock):
    from autosali.demo_three_strategy import exit_signal

    book = host.tick(0)
    name = next(iter(book))
    h = book[name]["holding"]
    account = host.account()
    pos = account.positions[name]
    b = Binding(
        host.session._journal.session_id,
        host.run.exploration.pin,
        name,
        h["clOrdId"],
        h["exitAt"],
        int(abs(pos.net)),
    )

    def preview(binding, kind="hold"):
        return host.run.preview_exit(
            host.session,
            account,
            binding,
            mode=MODE,
            lot=D(1),
            liquidation=D(".1") if pos.net > 0 else D(9999),
            now=clock[0],
            payload={"action": kind},
            signals=SIGNALS,
        )

    assert preview(b).reason == "wait"
    with pytest.raises(Rejected):
        preview(replace(b, session="other"))
    assert exit_signal(host.run, D(1), D(100), D("99.4")) == "strategy_stop"
    assert exit_signal(host.run, D(1), D(100), D("101.2")) == "strategy_profit"
    clock[0] = b.target
    account = host.account()
    assert preview(b).reason == "hold"
    assert preview(b, "exit").reduction.requested == b.lots
    clock[0] += 30000
    account = host.account()
    with pytest.raises(Rejected):
        preview(b)
    account.stops.clear()
    assert preview(b).reason == "unprotected"
    assert host.session._state["book"] == book
