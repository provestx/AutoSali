"""全程使用合成账本。没有账户对象、传输器和远端委托。"""

from decimal import Decimal as D

import pytest

from autosali.abi.pair_review import Inventory, Leg, Limits, PairIntent, Quote
from autosali.abi.pair_store import PairStore
from autosali.settings import Rejected

T = 1798761600000
STEP = 900000
NAMES = ("BTC-USDT-SWAP", "ETH-USDT-SWAP")


def decide(store, t, units):
    held = store.load().positions
    inv = Inventory(held, held, frozenset(NAMES), D(10000), D(10000), t, True, True, True)
    quotes = tuple(
        Quote(s, *map(D, ["1", "1", "1", "1", "100", "99", "101", "10", "10", "5", "1"]), t)
        for s in NAMES
    )
    legs = tuple(Leg("one", s, D(n)) for s, n in zip(NAMES, (units, -units), strict=True))
    intent = PairIntent(legs, t, t + STEP, t + 5000, "隔离测试目标")
    return store.review(
        intent,
        inventory=inv,
        limits=Limits(5, 1000, 5000, 5000, STEP),
        quotes=quotes,
        now_ms=t,
        expected_pin=store.snapshot().pin,
    )


def test_lifecycle(tmp_path):
    path = tmp_path / "cycle.sqlite"
    config = {
        "account": "synthetic-closed",
        "session": "one",
        "digests": tuple(str(i) * 64 for i in range(4)),
    }
    store = PairStore.create(path, **config)
    assert decide(store, T, 2).action == "OPEN"
    a, b = store.load().pending
    partial = {
        "sequence": 1,
        "status": "partial",
        "filled": D(1),
        "fee": D(".01"),
        "ack_ms": T + 10,
    }
    store.acknowledge(a.key, **partial)
    snap = store.snapshot()
    store = PairStore.open(path, expected_pin=snap.pin, **config)
    store.acknowledge(a.key, **partial)
    assert store.snapshot() == snap and decide(store, T, 2).action == "PROTECT_ONLY"
    with pytest.raises(Rejected):
        store.acknowledge(a.key, sequence=3, status="filled", filled=D(2), ack_ms=T + 15)
    store.acknowledge(a.key, sequence=2, status="filled", filled=D(2), ack_ms=T + 20)
    store.acknowledge(b.key, sequence=1, status="filled", filled=D(2), ack_ms=T + 25)
    assert decide(store, T + STEP, 2).action == "RETAIN"
    for i, size in ((2, 1), (3, 0)):
        t = T + i * STEP
        result = decide(store, t, size)
        assert result.action == "REDUCE_ONLY"
        for ticket in store.load().pending:
            assert ticket.reduce_only
            store.acknowledge(
                ticket.key, sequence=1, status="filled", filled=D(1), ack_ms=t + 30, fee=D(".01")
            )
        assert all(abs(x.units) == size for x in store.load().positions)
    end = store.snapshot()
    assert not store.load().positions and not store.load().pending and not store.load().residual
    assert end.fees == D(".05") and end.cursor == 7
    assert decide(store, T + 4 * STEP, 0).action == "FLAT"
    with pytest.raises(Rejected):
        PairStore.open(path, expected_pin=snap.pin, **config)
