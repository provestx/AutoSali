"""只用合成公开行情和内存模拟传输。"""

import json
import zlib
from decimal import Decimal
from threading import Event
from types import SimpleNamespace as NS

import pytest
import test_explore_host as venue
from test_local_risk import T

from autosali import market_observer as capture
from autosali.abi.public_minutes import PublicMinute
from autosali.flow_market import MINUTE, STEP, Book, FlowMarket
from autosali.settings import Rejected

exchange, clock, market, venues, host = (
    venue.exchange,
    venue.clock,
    venue.market,
    venue.venues,
    venue.host,
)


def packet(t):
    book = Book(NS(clock=lambda: (t - 40000, 2)))
    names = ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP", "XRP-USDT-SWAP")
    book.prepare(t, {k: {"listTime": "1"} for k in names})
    tails = {}
    for k in names:
        for stamp in range(book.end - STEP, book.end, MINUTE):
            bar = PublicMinute(k, stamp, t - 55000, t - 54000, 1, *([Decimal("1.230")] * 7))
            book._insert(k, [bar])
        tails[k] = ((), None, 1, t - 55000, 1)
    data, proof, ranks, _ = book.packet(t, tails, dict.fromkeys(names, ((), None)))
    return book, data, proof, ranks


def read(observer, t):
    path = observer.root / "observer-v1" / observer.run / f"{t}.json.zlib"
    assert path.stat().st_mode & 0o077 == 0
    return json.loads(zlib.decompress(path.read_bytes()))


def test_capture(tmp_path):
    o = capture.Observer(tmp_path)
    market = FlowMarket.__new__(FlowMarket)
    market.observer = o
    book, data, proof, ranks = packet(T)
    market._observe(T, book, data, proof, ranks)
    data["uncertainty_ms"] = 5000
    book.prepare(T + STEP, book.specs)
    market._observe(T)
    market._observe(T + STEP)
    o.queue.join()
    market._observe(T + 3 * STEP, *packet(T + 3 * STEP))
    o.queue.join()
    o.close()
    o.worker.join(3)
    assert not o.worker.is_alive()
    assert o.samples == 2 and o.missing == 2 and not o.errors
    row = read(o, T)
    assert row["prediction"] is None and row["reason"] == "no_adapter"
    raw = row["market"]
    assert raw["uncertainty_ms"] == 2 and raw["ready_ms"] == T - 40000
    bars = raw["bars"][ranks[0]]
    assert len(bars) == 15 and bars[-1]["open_ms"] == T - 2 * MINUTE
    assert bars[-1]["received_ms"] == T - 55000 and bars[-1]["ready_ms"] == T - 54000
    assert bars[-1]["open"] == "1.230"
    assert read(o, T + STEP)["market"] is None
    assert read(o, T + 3 * STEP)["losses"]["missing"] == 2


def test_control(tmp_path):
    o = capture.Observer(tmp_path)
    session = NS(_fifteen=NS(market=NS(observer=o)))
    control = NS(demo=NS(session=session), managed=True, window=True, account=None, stopping=False)

    def send(window=True, **kw):
        return capture.dispatch(control, {"op": "demoObserver", **kw}, window)["observer"]

    try:
        assert send()["mode"] == "capture"
        for bad in (
            {"run": "old", "enabled": False},
            {"run": o.run, "enabled": 1},
            {"order": True},
            {"window": False},
        ):
            with pytest.raises(Rejected):
                send(**bad)
        assert not send(run=o.run, enabled=False)["enabled"]
        o.offer(T)
        assert send(run=o.run, enabled=True)["enabled"]
        o.offer(T + STEP)
        assert o.missing == 1
    finally:
        o.close()
        o.worker.join(3)
    with pytest.raises(Rejected):
        send()


@pytest.mark.postgres
def test_orders_during_blocked_sink(host, venues, tmp_path, monkeypatch):
    started, release = Event(), Event()
    save = capture._save

    def fail(*args):
        started.set()
        release.wait(10)
        raise OSError("disk unavailable")

    monkeypatch.setattr(capture, "_save", fail)
    o = capture.Observer(tmp_path)
    feed = host.run.market
    feed.observer = o
    try:
        FlowMarket._observe(feed, T, *packet(T))
        assert started.wait(2)
        for i in range(1, 5):
            FlowMarket._observe(feed, T + i * STEP, *packet(T + i * STEP))
        assert o.dropped == 2 and o.samples == 0
        venue.test_host(host, venues)
        assert o.errors == 0 and o.writing
        release.set()
        o.queue.join()
        assert o.errors == 3
        monkeypatch.setattr(capture, "_save", save)
        o.offer(T + 5 * STEP, *packet(T + 5 * STEP))
        o.queue.join()
        assert o.samples == 1
        assert read(o, T + 5 * STEP)["losses"] == {"missing": 0, "dropped": 2, "errors": 3}
    finally:
        release.set()
        o.close()
        o.worker.join(3)


def baseline(t, data, ranks):
    from dataclasses import replace

    forecast = venue.fixture(1, 5, t=t, names=ranks)[3]
    return tuple(
        NS(
            receipt=replace(
                group.receipt,
                synthetic=False,
                input_received_ms=data["received_ms"],
                ready_ms=data["ready_ms"],
                uncertainty_ms=2,
            ),
            spec=group.spec,
            require_current=group.require_current,
        )
        for group in forecast.groups
    )


def test_bridge(tmp_path):
    from autosali import passive_bridge as bridge

    book, data, proof, ranks = packet(T)
    book.restored[ranks[1]] = (T - 2 * MINUTE,)
    groups = baseline(T, data, ranks)
    o = capture.Observer(tmp_path)
    o.offer(T, book, data, proof, ranks, ("a" * 64, groups, (T - 1000, 2)))
    o.queue.join()
    o.close()
    assert not o.errors
    root = tmp_path / "observer-v1" / o.run / "bridge"
    files = list((root / "minute").glob("*/*.json"))
    assert len(files) == 15
    row = json.loads(files[0].read_bytes())
    assert row["rows"][ranks[0]] == [1.23, 1.23, T - 55000, 1]
    raw = next((root / "forecast").glob("*/*.json")).read_bytes()
    record = json.loads(raw)
    assert raw == bridge.wire(record)
    assert record["rows"][ranks[0]] == [[0.7, 5, -60, 60]] * 4
    assert record["history_start_ms"] == T - 2866 * MINUTE
    assert record["first_ms"][ranks[0]] == T - 55000
    assert record["first_ms"][ranks[1]] is None
    last = json.loads(max(files).read_bytes())
    assert last["rows"][ranks[1]][2] is None
    assert record["prediction_ms"] == T - 3000
    with pytest.raises(FileExistsError):
        bridge.publish(root, T, record)
    with pytest.raises(Rejected):
        bridge.forecast(
            T,
            ("a" * 64, venue.fixture(1, 5, t=T, names=ranks)[3].groups, (T - 1000, 2)),
            (book.cache, book.specs, data, proof, ranks),
        )


def test_clock_only_valid_projection(tmp_path):
    from autosali import passive_bridge as bridge
    from autosali.okx.demo_clock import Anchor, ExchangeTime, ticks

    clock = ExchangeTime(lambda: T, lambda code, **kw: Rejected(code))
    with pytest.raises(Rejected):
        bridge.project(tmp_path, clock)
    assert not list(tmp_path.iterdir())
    clock.anchor = Anchor(ticks(), T, 0, 2)
    clock.valid = True
    bridge.project(tmp_path, clock)
    raw = (tmp_path / "clock.json").read_bytes()
    assert raw == (tmp_path / "clock-history.jsonl").read_bytes()
    assert T <= json.loads(raw)["server_ms"] < T + 250


@pytest.mark.postgres
def test_failed_handoff_during_order_consumption(host, venues):
    feed = host.run.market
    take = feed.take_group
    calls = []

    def reject(target):
        calls.append(target)
        raise RuntimeError("observer offline")

    def consume(forecast):
        FlowMarket._observe(feed, forecast.target_ms)
        return take(forecast)

    feed.observer = NS(offer=reject)
    feed.take_group = consume
    venue.test_host(host, venues)
    assert calls


def test_low_disk_only_loses_capture(tmp_path, monkeypatch):
    monkeypatch.setattr(capture.shutil, "disk_usage", lambda path: NS(free=1024))
    o = capture.Observer(tmp_path)
    o.offer(T, *packet(T))
    o.queue.join()
    o.close()
    assert o.errors == 1 and not o.samples and not list(tmp_path.rglob("*.json"))
