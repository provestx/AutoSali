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


def test_incremental_public_replay(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from autosali.abi.flow_history import replay
    from autosali.flow_checkpoint import Cache
    from autosali.flow_history_feed import History
    from autosali.flow_market_feed import STEP, Book

    if not os.getenv("FLOW_REPLAY_INPUTS"):
        pytest.skip("需要固定的模拟数据和算子")
    root = Path(os.environ["FLOW_REPLAY_INPUTS"])
    release = root / "release"
    material = demo_flow.inspect(
        (release / "manifest.json").read_bytes(),
        lambda p: (release / (p + ".bin")).read_bytes(),
        strategy_raw=encode(decode((root / "strategy.json").read_bytes())["intent"]),
    )
    monkeypatch.setattr(flow_install, "directory", lambda: root / "operators")
    pair = SimpleNamespace(kernel=flow_install.kernel(), materials=material)
    names = ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP", "XRP-USDT-SWAP")
    specs = {k: {"instId": k, "listTime": "1500000000000"} for k in names}

    def load(t):
        feed = public_sample(t)
        book = Book(feed)
        book.prepare(t, specs)
        history = History(book, Cache(tmp_path))
        history.collect(t, deadline=t + STEP)
        return history, feed

    cold, first = load(T)
    assert first.count > 4 * 2865
    rows = {}
    for stamp in cold.stamps:
        slot = cold.slot(stamp)
        rows[stamp] = cold.cache.baseline(
            pair, stamp, slot, lambda s=stamp, x=slot: replay(pair, s, x, first.sync)
        )
    assert len(rows) == 96
    warm, second = load(T)
    assert second.count == 0
    for stamp in warm.stamps:
        assert (
            warm.cache.baseline(pair, stamp, warm.slot(stamp), lambda: pytest.fail("重复复算"))
            == rows[stamp]
        )
    rolling, third = load(T + STEP)
    assert third.count == 4 * 15 and len(rolling.q15(T)) == 4


def public_sample(target):
    from threading import Event

    from autosali.abi.public_funding import Funding
    from autosali.abi.public_minutes import PublicMinute
    from autosali.flow_market_feed import HOUR, MINUTE, STEP

    class PublicSample:
        def __init__(self, t):
            self.stop = Event()
            self.t = t
            self.at = t - STEP + 1000
            self.history_catalog = (t, (PIN, self.at, self.at, 0), {})
            self.count = self.fee_calls = 0
            self.dates = tuple(range(T - 64 * HOUR, T, 4 * HOUR))

        def sync(self):
            return self.at, 0

        clock = sync

        def batch(self, func, items, *a, **kw):
            return {k: func(k) for k in items}, {}

        def bars(self, spec, right, count):
            self.count += count
            return [
                PublicMinute(
                    spec["instId"],
                    ts,
                    self.at,
                    self.at,
                    0,
                    Decimal(100),
                    Decimal(102),
                    Decimal(98),
                    Decimal(100) + Decimal((ts // MINUTE) % 7) / 100,
                    Decimal(2000),
                    Decimal(2000),
                    Decimal(200000),
                )
                for ts in range(right - count * MINUTE, right, MINUTE)
            ]

        def schedule(self, k, start, end):
            return tuple(x for x in self.dates if start - 9 * HOUR < x <= end), self.sync()

        def history(self, k, after, limit):
            self.fee_calls += 1
            return [
                Funding(
                    source="history",
                    symbol=k,
                    received_ms=self.at,
                    uncertainty_ms=0,
                    funding_ms=x,
                    funding_rate=Decimal(".0001"),
                    realized_rate=Decimal(".0001"),
                    method="current_period",
                    formula_type="withRate",
                )
                for x in self.dates
                if x < after
            ]

    return PublicSample(target)
