"""不连接行情和账户。"""

from decimal import Decimal
from threading import Event, Lock
from types import SimpleNamespace as NS

from test_local_risk import T

from autosali.abi.public_minutes import PublicMinute
from autosali.flow_checkpoint import Cache
from autosali.flow_history_feed import _Asset
from autosali.flow_market import STEP, FlowMarket
from autosali.flow_market_tape import Tape


def test_restore(tmp_path):
    cache = Cache(tmp_path)
    spec = {"instId": "BTC-USDT-SWAP", "listTime": "1"}
    a = _Asset(spec)
    a.bars[T] = PublicMinute(spec["instId"], T, T + 61000, T + 61000, 0, *([Decimal("1.230")] * 7))
    a.prior = (T,)
    a.anchor = (T + 1, 0)
    assert cache.checkpoint(a)
    b = _Asset(spec)
    assert (
        Cache(tmp_path).restore(b) == 1
        and b.bars == a.bars
        and b.prior == a.prior
        and b.anchor == a.anchor
    )
    assert cache.restore(_Asset({**spec, "listTime": "2"})) == 0
    cache._path(["bars", spec]).write_bytes(b"broken")
    assert cache.restore(_Asset(spec)) == 0


def test_background_snapshot_and_orphan(tmp_path):
    m = FlowMarket.__new__(FlowMarket)
    m._history = Cache(tmp_path)
    m._tape = Tape(tmp_path, "a" * 64)
    m._first_live = m._worker = None
    m._baseline, m._status, m._prefix = {}, {}, {}
    m._lock = Lock()
    m._book = NS(cache={"x": {1: 1}}, conflicts={}, edges={})
    m._feed = NS(history_catalog=(T, (), {}))
    m._pair = NS(store=NS(_profile=lambda t: "p", _path=lambda p, t, k: tmp_path / f"{t}.{k}"))
    start, done = Event(), Event()
    stamp = T - 9 * STEP

    def slow(t, book, catalog, missing):
        start.set()
        done.wait(3)
        if book.cache["x"][1] == 1 and stamp in missing:
            m._baseline[stamp] = "ok"

    m._prepare_history = slow
    assert m._bootstrap(T, {}, None) == ({}, None)
    assert start.wait(2)
    m._book.cache["x"][1] = 2
    assert m._bootstrap(T, {}, None, schedule=False) == ({}, None)
    done.set()
    m._worker.join(3)
    assert m._bootstrap(T, {}, None, schedule=False)[0] == {stamp: "ok"}
    (tmp_path / f"{stamp}.forecast").touch()
    assert m._bootstrap(T, {}, None, schedule=False) == ({}, None)


def test_diagnostic_not_receipt(tmp_path):
    from autosali.updates.payload import decode

    tape = Tape(tmp_path, "b" * 64)
    data = {
        "targetMs": T,
        "ready": 279,
        "historyReady": 41,
        "feeReady": 0,
        "mature": 0,
        "history": 0,
    }
    tape.diagnostic(T, data)
    tape.diagnostic(T, {"targetMs": T})
    with tape.connect() as db:
        assert decode(db.execute("select data from progress where t=?", (T,)).fetchone()[0]) == data
    assert not tape.pins(T + 9 * STEP)


def test_independent_rechecks(tmp_path):
    spec = {"instId": "BTC-USDT-SWAP", "listTime": "1"}
    cache = Cache(tmp_path)
    legacy = {"bars": {}, "fees": {}, "prior": (), "anchor": None, "until": 0, "conflict": 0}
    assert cache.save(["bars", spec], legacy)
    asset = _Asset(spec)
    asset.rechecked[T] = (T, 1)
    cache.restore(asset)
    assert asset.rechecked == {}
    asset.rechecked[T] = (T + 1, 0)
    assert cache.checkpoint(asset)
    other = _Asset(spec)
    Cache(tmp_path).restore(other)
    assert other.rechecked == asset.rechecked


def test_reopen_minute_checkpoint_and_fetch_only_new_minutes(tmp_path):
    from autosali.flow_history_feed import History
    from autosali.flow_market_feed import MINUTE, Book

    symbol = "BTC-USDT-SWAP"
    spec = {"instId": symbol, "listTime": "1500000000000"}

    def load(target):
        now = target - STEP + 1000
        requests = []

        def bars(spec, end, count):
            requests.append(count)
            return [
                PublicMinute(symbol, ts, now, now, 0, *([Decimal(1)] * 7))
                for ts in range(end - count * MINUTE, end, MINUTE)
            ]

        feed = NS(
            stop=Event(),
            sync=lambda: (now, 0),
            clock=lambda: (now, 0),
            history_catalog=(target, (), {}),
            bars=bars,
            batch=lambda fn, items, *args, **kwargs: ({k: fn(k) for k in items}, {}),
        )
        book = Book(feed)
        book.prepare(target, {symbol: spec})
        history = History(book, Cache(tmp_path))
        history.collect(target, deadline=target + STEP)
        return sum(requests), history.hits

    count, hits = load(T)
    assert count > 96 * 15 and hits == 0
    assert load(T) == (0, count)
    assert load(T + STEP) == (15, count - 15)


def test_interrupt_during_recheck_keeps_completed_evidence(tmp_path):
    import pytest

    from autosali.settings import Rejected

    def interrupt():
        raise Rejected("历史预热稍后继续")

    spec = {"instId": "BTC-USDT-SWAP", "listTime": "1"}
    cache = Cache(tmp_path)
    asset = _Asset(spec)
    asset.rechecked[T] = (T + 1, 0)
    asset.until = T
    asset.summary = {T: (None, 0), T + STEP: (None, 0)}
    asset.missing = lambda stamp: ["15"]
    history = NS(cache=cache, stamps=(T, T + STEP), check_time=interrupt, book=NS(feed=None))
    with pytest.raises(Rejected, match="稍后继续"):
        asset.supplement(history, spec["instId"])
    restored = _Asset(spec)
    Cache(tmp_path).restore(restored)
    assert restored.until == T and restored.rechecked == {T: (T + 1, 0)}
