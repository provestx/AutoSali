from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal as D
from threading import Barrier

import pytest

from autosali.ledger.book import Book
from autosali.ledger.repository import Journal, data, load
from autosali.ledger.types import Entry, Fill, Protection, Reason, Status
from autosali.market import FIVE, HOUR
from autosali.models import Instrument, Side
from autosali.risk.portfolio import Denied, StudyLimits, Terms
from autosali.store import database

LIMITS = StudyLimits("B", D(".1"), D(".01"), 2, 2000)
COINS = [f"X{i}-USDT-SWAP" for i in range(6)]
S = COINS[0]


def new():
    b = Book("offline-01", LIMITS, pool=set(COINS), reconciled=True)
    b.monitor(HOUR, 0)
    return b


def entry(s=S, side=Side.LONG, close=HOUR, version=1, adding=False):
    i = Instrument(s, D(".1"), D(1), D(1), D(".1"), D(125), 1)
    mark = D(100 + 10 * side if adding else 100)
    t = Terms(D(10000), D(10000), mark, D(0), D(0), D(1), {1: D(0 if side == Side.LONG else 200)})
    return Entry(
        i,
        side,
        version,
        close,
        D(100),
        mark,
        D(100 + (6 if adding else -2) * side),
        D(100 + (5 if adding else -5) * side),
        t,
        True,
    )


def protect(b, s, at):
    p = b.positions[s]
    proof = Protection(s, Side(-p.side), p.backup, p.quantity, "mark", True, True, True, "99", at)
    return b.verify(
        s,
        proof,
        at,
        liquidation=D(0 if p.side == Side.LONG else 200),
        dynamic_buffer=D(1),
        mark=p.mark,
    )


def complete(b, o, qty, at, *, no_orders=True):
    if qty:
        b.fill(Fill(o.client_id + "-t", o.client_id, D(qty), o.price or D(100), D(0), at))
    actual = (
        b.positions[o.symbol].quantity * b.positions[o.symbol].side
        if o.symbol in b.positions
        else D(0)
    )
    assert b.reconcile_order(
        o.client_id, cumulative=D(qty), actual=actual, terminal=True, no_orders=no_orders, at=at
    )
    if actual:
        assert protect(b, o.symbol, at)


def open_position(b, s=S, side=Side.LONG, qty=100):
    o = b.reserve(entry(s, side), HOUR)
    complete(b, o, qty, HOUR)
    return b.positions[s]


def test_ioc_unknown_and_unverified_not_safe():
    b = new()
    order = b.reserve(entry(), HOUR)
    b.receipt(order.client_id, None)
    assert order.status == Status.UNKNOWN and order.remainder_risk().backup == 50
    with pytest.raises(Denied):
        b.reserve(entry(COINS[1]), HOUR)
    fill = Fill("t1", order.client_id, D(60), D(100), D(0), HOUR + 1)
    assert b.fill(fill) and not b.fill(fill)
    assert b.positions[S].first == 60 and not b.protected(b.positions[S])
    assert not b.reconcile_order(
        order.client_id, cumulative=D(60), actual=D(0), terminal=True, no_orders=False, at=HOUR + 1
    )
    assert order.pending and order.remainder_risk().notional == 400
    assert b.reconcile_order(
        order.client_id, cumulative=D(60), actual=D(60), terminal=True, no_orders=False, at=HOUR + 2
    )
    assert protect(b, S, HOUR + 3)
    with pytest.raises(Denied):
        b.reserve(entry(), HOUR + 4)
    assert b.positions[S].protection.quantity == 60 and len(b.orders) == 1


def test_transaction_and_slots():
    b = new()
    for s in COINS[:5]:
        assert b.reserve(entry(s), HOUR).quantity == 100
    with pytest.raises(Denied):
        b.reserve(entry(COINS[5]), HOUR)
    first = next(iter(b.orders.values()))
    complete(b, first, 0, HOUR)
    with pytest.raises(Denied):
        b.reserve(entry(), HOUR)
    b.reserve(entry(COINS[5]), HOUR)
    assert len(b.occupied()) == 5


@pytest.mark.postgres
def test_concurrent_last_slot_and_rollback(pg_db):
    conn, dsn, schema = pg_db
    repo = Journal(conn)
    initial = new()
    repo.create(initial)
    account = initial.account
    for s in COINS[:4]:
        assert repo.apply(account, s, "开仓", HOUR, lambda b, s=s: open_position(b, s))
    both = Barrier(2)

    def compete(s):
        with database(dsn, schema=schema) as other:
            both.wait(timeout=5)
            try:
                return Journal(other).apply(
                    account, s, "开仓", HOUR, lambda b: b.reserve(entry(s), HOUR)
                )
            except Denied:
                return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(compete, COINS[4:])) == [False, True]
    assert len(repo.read(account).occupied()) == 5
    assert not repo.apply(account, S, "开仓", HOUR, lambda _: pytest.fail())

    def fail(b):
        b.monitor(HOUR + FIVE, 3)
        raise RuntimeError

    with pytest.raises(RuntimeError):
        repo.apply(account, "fault", "故障", HOUR + FIVE, fail)
    assert repo.read(account).breaker.level == 0
    assert conn.execute("select count(*) from offline_intents").fetchone() == (5,)
    assert conn.execute("select count(*) from offline_journal").fetchone() == (5,)


def test_ordinary_partial_exit_and_missing_receipt():
    b = new()
    open_position(b)
    b.request_exit(S, D(60), Reason.REVERSAL)
    (one,) = b.dispatch(HOUR + 1, {S: D(99)})
    assert one.quantity == 40 and one.reduce_only and one.ioc
    b.receipt(one.client_id, None)
    assert b.dispatch(HOUR + 2, {}) == []
    complete(b, one, 25, HOUR + 3)
    (two,) = b.dispatch(HOUR + 4, {})
    assert two.quantity == 15 and not two.ioc and two.reduce_only
    complete(b, two, 15, HOUR + 5)
    assert b.positions[S].quantity == 60 and not b.exits


@pytest.mark.parametrize("side", [Side.LONG, Side.SHORT])
def test_half_once_escalate_flat_and_manual_recovery(side):
    b = new()
    open_position(b, side=side)
    at = HOUR + FIVE
    assert b.monitor(at, 2)
    (half,) = b.dispatch(at, {})
    assert half.quantity == 50 and half.reduce_only
    assert not b.monitor(at, 2)
    assert not b.monitor(at + FIVE, 2)
    assert b.monitor(at + 2 * FIVE, 3)
    assert not b.dispatch(at + 2 * FIVE, {})
    complete(b, half, 30, at + 2 * FIVE)
    after = load(data(b), b.account)
    (rest,) = after.dispatch(at + 2 * FIVE, {})
    assert rest.quantity == 70 and rest.reduce_only and not rest.ioc
    complete(after, rest, 70, at + 2 * FIVE, no_orders=False)
    assert S in after.occupied()
    now = at + 2 * FIVE + 6 * HOUR
    after.monitor(now, 0)
    assert after.breaker.level == 3
    with pytest.raises(ValueError):
        after.recover(now, flat_at_exchange=True, no_orders=True, reviewed=True, confirmed=True)
    assert after.release(S, no_orders=True)
    after.recover(now, flat_at_exchange=True, no_orders=True, reviewed=True, confirmed=True)
    assert after.breaker.level == 0 and after.entry_after == now


@pytest.mark.parametrize("side", [Side.LONG, Side.SHORT])
def test_add_lock_off_pool_on_restart_and_rollback(side):
    b = new()
    p = open_position(b, side=side, qty=60)
    for symbol in COINS[1:5]:
        open_position(b, symbol)
    b.pool.remove(S)
    b.monitor(2 * HOUR, 0)
    p.stage = "trailing"
    p.mark = D(100 + 10 * side)
    p.normal, p.backup = D(100 + 6 * side), D(100 + 5 * side)
    assert protect(b, S, 2 * HOUR)
    add = entry(side=side, close=2 * HOUR, adding=True)
    with pytest.raises(Denied):
        b.reserve(entry(COINS[5], close=2 * HOUR), 2 * HOUR)
    with pytest.raises(Denied):
        b.reserve(replace(add, strong=False), 2 * HOUR)
    with pytest.raises(Denied):
        b.reserve(replace(add, backup=p.backup + side), 2 * HOUR)
    order = b.reserve(add, 2 * HOUR)
    assert order.quantity == 30
    complete(b, order, 25, 2 * HOUR)
    b.request_exit(S, D(65), Reason.HALF)
    (reduce,) = b.dispatch(2 * HOUR, {})
    complete(b, reduce, 20, 2 * HOUR)
    assert p.added == 25 and p.first == 60
    b.publish("新版", confirmed=True)
    b.publish("回滚", confirmed=True, rollback=1)
    b = load(data(b), b.account)
    assert b.version == 3 and b.positions[S].version == 1 and b.positions[S].added == 25
    b.monitor(3 * HOUR, 0)
    with pytest.raises(Denied):
        b.reserve(replace(add, close_ms=3 * HOUR, version=3), 3 * HOUR)
    b.signal_on_position(S, 3, Side(-side), 3 * HOUR)
    assert not b.exits
    b.signal_on_position(S, 1, Side(-side), 3 * HOUR)
    assert b.exits[S].target == 0


@pytest.mark.parametrize("side", [Side.LONG, Side.SHORT])
def test_protection_retry_timeout_and_recover(side):
    b = new()
    p = open_position(b, side=side)
    params = {
        "liquidation": D(0 if side == Side.LONG else 200),
        "dynamic_buffer": D(1),
        "mark": D(100),
    }
    bad = replace(p.protection, quantity=D(99))
    assert not b.verify(S, bad, HOUR + 1, **params)
    assert b.protection_action(S, HOUR + 2) == "先查有效保护"
    assert b.protection_action(S, HOUR + 3, retryable_rejection=True) == "补挂一次"
    assert b.protection_action(S, HOUR + 4, retryable_rejection=True) == "先查有效保护"
    assert b.protection_action(S, HOUR + 2000) == "先查有效保护"
    assert b.protection_action(S, HOUR + 2001, online=False) == "等待实仓核实"
    assert not b.dispatch(HOUR + 2002, {})
    assert not b.restore(
        HOUR + 2003, account_ok=True, market_ok=True, protections_ok=False, orders_ok=True
    )
    (emergency,) = b.dispatch(HOUR + 2004, {})
    assert emergency.reduce_only and not emergency.ioc
    assert protect(b, S, HOUR + 2005)
    assert not b.dispatch(HOUR + 2005, {})
    complete(b, emergency, 70, HOUR + 2006)
    assert p.quantity == 30 and p.protection.quantity == 30
    (again,) = b.dispatch(HOUR + 2007, {})
    assert again.quantity == 30 and again.side == -side


@pytest.mark.parametrize("side", [Side.LONG, Side.SHORT])
def test_staged_stop_requires_fresh_confirmation(side):
    b = new()
    p = open_position(b, side=side)
    original = p.protection
    params = {"be_r": D(1), "trail_r": D(2), "normal_multiple": D(1), "backup_multiple": D(2)}
    assert b.trail(S, HOUR + 1, D(100 + side * 2), D(1), **params)
    assert p.stage == "breakeven" and p.normal == p.backup == D(100) and not b.protected(p)
    assert not b.verify(
        S,
        original,
        HOUR + 2,
        liquidation=D(0 if side == Side.LONG else 200),
        dynamic_buffer=D(1),
        mark=p.mark,
    )
    assert protect(b, S, HOUR + 2)
    assert b.trail(S, HOUR + 3, D(100 + side * 6), D(1), **params)
    assert p.stage == "trailing" and p.normal == D(100 + side * 5) and p.backup == D(100 + side * 4)
    assert not b.trail(S, HOUR + 4, D(100 + side * 6), D(4), **params)
    assert p.normal == D(100 + side * 5)
    b.trail(S, HOUR + 5, D(100 + side * 5), D(1), **params)
    assert b.exits[S].reason == Reason.TRAIL


def test_delisting_pending_late_fill_suspension_and_deadline():
    b = new()
    o = b.reserve(entry(), HOUR)
    b.delist(S, suspended=True)
    assert o.cancel_required
    complete(b, o, 60, HOUR + 1)
    assert b.exits[S].blocked and not b.dispatch(HOUR + 1, {S: D(100)})
    b.delist(S)
    (ioc,) = b.dispatch(HOUR + 2, {S: D(100)})
    assert ioc.ioc
    b.delist(S, urgent=True)
    assert ioc.cancel_required
    complete(b, ioc, 25, HOUR + 3)
    (rest,) = b.dispatch(HOUR + 4, {})
    assert rest.quantity == 35 and not rest.ioc and rest.reduce_only
    complete(b, rest, 35, HOUR + 5)
    b.monitor(2 * HOUR, 0)
    b.pool.add(S)
    with pytest.raises(Denied):
        b.reserve(entry(close=2 * HOUR), 2 * HOUR)


def test_late_fill_during_breaker():
    b = new()
    o = b.reserve(entry(), HOUR)
    b.monitor(HOUR + FIVE, 2)
    complete(b, o, 55, HOUR + FIVE + 1)
    (rest,) = b.dispatch(HOUR + FIVE + 1, {})
    assert rest.quantity == 28 and b.exits[S].target == 27
    complete(b, rest, 28, HOUR + FIVE + 2)
    b.monitor(HOUR + 2 * FIVE, 2)
    assert not b.exits


def test_local_global_fault_and_stale_signal():
    b = new()
    b.fault(HOUR, S, isolated=True)
    with pytest.raises(Denied):
        b.reserve(entry(), HOUR)
    b.reserve(entry(COINS[1]), HOUR)
    b.restore_symbol(S, HOUR + 1)
    with pytest.raises(Denied):
        b.reserve(entry(), HOUR + 1)
    b.fault(HOUR + 2, "BTC-USDT-SWAP", isolated=True)
    with pytest.raises(Denied):
        b.reserve(entry(COINS[2]), HOUR + 3)
    assert b.restore(HOUR + 4, account_ok=True, market_ok=True, orders_ok=True, protections_ok=True)
    with pytest.raises(Denied):
        b.reserve(entry(COINS[2]), HOUR + 5)


def test_replay_deterministic():
    from autosali.ledger.replay import report

    first = report()
    assert first == report()
    for key in ("多仓", "空仓"):
        assert [e["账本余仓"] for e in first[key]] == [0, 60, 60, 50, 15, 15, 0, 0, 0]
        assert [e["熔断"] for e in first[key]][-2:] == [3, 0]
