"""十五分钟签发窗。合成账户、交易所时钟和已冻结输入，真实逐币核验、意图登记及漏签记录。"""

import json
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest
from test_demo_fifteen import BTC, ETH, Frozen, T

from autosali.demo_fifteen import STEP, Run
from autosali.okx import demo_clock
from autosali.okx.demo import DemoError
from autosali.updates import deployment


class Window:
    def __init__(self, count=44, *, installed=None):
        self.symbols = [BTC, ETH, *(f"C{i}-USDT-SWAP" for i in range(2, count))]
        self.model = Frozen()
        self.run = Run(installed or self.model, self.model.policy, 5, T - 300000)
        self.events = []
        self.session = SimpleNamespace(
            _state={},
            _view={},
            _binding=SimpleNamespace(api=self),
            _save=self.save,
            timeline_ms=self.account_clock,
        )
        self.account = SimpleNamespace(positions={})
        self.available = set(self.symbols)
        self.queries = []
        market = self.run.market
        market.target = T
        market.total = count
        market.catalog = {"digest": "c" * 64, "received": T - 300000}
        market.candidates = dict.fromkeys(self.symbols, (100, Decimal(1), T - 300000))
        market.warm = set(self.symbols)
        for name in self.symbols:
            market.ready[name] = {
                "request": {
                    "target_start_ms": T,
                    "horizon_seconds": 900,
                    "primary": {"symbol": name, "bars": [{"close": 100}]},
                    "instrument": {"instId": name, "ctVal": "0.01"},
                    "extrapolate": name != BTC,
                }
            }

    def save(self, *events, **changes):
        self.events.extend(events)
        self.session._state.update(changes)

    def account_clock(self):
        return self.now

    def fifteen_quotes(self):
        self.queries.append(self.now)
        return dict.fromkeys(self.available, (100, Decimal(1), self.now))

    def step(self, *offsets):
        for offset in offsets:
            self.now = T + offset
            self.run.step(self.session, self.account)

    @property
    def outcome(self):
        return self.session._view["fifteenOutcome"]

    def assert_records(self, predictions, intents):
        for kind, expected in (("fifteen_minute", predictions), ("strategy_intent", intents)):
            rows = [e for e in self.events if e.get("predictionKind") == kind]
            assert len(rows) == len(expected)
            assert {e["instId"] for e in rows} == set(expected)
            assert all(e["targetStart"] == T for e in rows)
        assert set(self.run.registered) == set(intents)
        assert self.outcome["target"] == T
        assert self.outcome["predicted"] == len(predictions)
        assert self.outcome["registered"] == len(intents)
        misses = [e for e in self.events if e.get("slotMissed") is True]
        if predictions:
            assert not misses and not self.outcome.get("missedReason")
        else:
            assert self.outcome["missedReason"]
            assert len(misses) == 1
            assert misses[0]["reason"] == self.outcome["missedReason"]
            assert misses[0]["kind"] == "risk" and misses[0]["targetStart"] == T


def test_empty_quotes_can_recover_before_freeze():
    w = Window()
    w.available.clear()
    w.step(-35000)
    w.available.update(w.symbols)
    w.step(-29000, -4200, -1000)
    assert w.queries == [T - 35000, T - 29000]
    w.assert_records(w.symbols, w.symbols)


@pytest.mark.parametrize("available", [0, 43])
def test_unverified_cost_blocks_only_affected_intents(available):
    w = Window()
    w.available = set(w.symbols[:available])
    w.step(-35000, -29000, -20000, -13000, -4200, -1000)
    w.assert_records(w.symbols, w.available)
    assert w.outcome["unverified"] == 44 - available
    assert w.outcome["quotedCount"] == available
    assert w.outcome["registrationIssue"]
    assert [e["quoteMissing"] for e in w.events if "quoteMissing" in e] == [44 - available]


def test_warm_without_last_confirmed_minute_is_not_ready():
    w = Window()
    w.run.market.ready.clear()
    w.step(-35000, -4200, -1000)
    assert w.session._view["fifteenWarm"] == 44
    assert w.session._view["fifteenReady"] == 0
    w.assert_records([], [])


def test_step_skips_entire_issue_window_and_reports_previous_target_once():
    w = Window()
    w.step(-35000, -5200)
    w.run.retry_at = T + 2000  # 下一格暂不扫描，避免访问外部清单。
    w.step(0, 1)
    assert w.run.next == T + STEP
    assert w.outcome["issueLeftMs"] == w.outcome["batches"] == 0
    w.assert_records([], [])


@pytest.mark.parametrize("clock_error", ["future", "before_window", "late_receipt"])
def test_conflicting_or_late_worker_clock_cannot_authorize(clock_error):
    w = Window()
    batch = w.model.batch

    def conflicting(items, catalog):
        outputs = batch(items, catalog)
        if clock_error == "late_receipt":
            w.now = T
        else:
            for output in outputs.values():
                if clock_error == "future":
                    output["issued_at_ms"] = T - 3900  # 比实际回读快 300 ms。
                else:
                    output["inference_started_ms"] = T - 5001
        return outputs

    w.model.batch = conflicting
    w.step(-35000, -4200)
    w.assert_records([], [])


def test_invalid_symbols_in_one_batch_do_not_poison_other_outputs_or_batches():
    w = Window(194)
    batch = w.model.batch
    sizes = []

    def mixed(items, catalog):
        outputs = batch(items, catalog)
        sizes.append(len(items))
        if BTC in outputs:
            outputs[BTC]["issued_at_ms"] = T - 3900
            outputs["C2-USDT-SWAP"] = None
            outputs["C3-USDT-SWAP"]["catalog_sha256"] = "e" * 64
        return outputs

    w.model.batch = mixed
    w.step(-35000, -4200, -1000)
    assert sorted(sizes) == [2, 192]
    assert w.outcome["inferredCount"] == 193
    good = set(w.symbols) - {BTC, "C2-USDT-SWAP", "C3-USDT-SWAP"}
    w.assert_records(good, good)


@pytest.mark.parametrize("case", ["ok", "clock_changed", "one_batch_timeout"])
def test_deployment_splits_44_and_verifies_anchor_per_batch(monkeypatch, case):
    # 仅替换隔离进程的调用，实际走部署的时钟快照、截止预算和分组。
    cap = Frozen.capability
    offer = {"digest": cap.digest, "build": cap.version, "first": T, "until": cap.until}
    info = dict(Frozen().info, first=T, until=cap.until, openUniverse=True, routes={}, horizon=900)
    w = Window(installed=deployment.Deployment(offer, b"", info))
    w.clock = demo_clock.ExchangeTime(w.account_clock, DemoError)
    w.clock.anchor = demo_clock.Anchor(1, T - 35000, 0, 10)
    w.clock.valid = True
    monkeypatch.setattr(demo_clock, "ticks", lambda: 1 + w.now - (T - 35000))
    batches = []

    def isolated(raw, offer, row, *, mode, timeout):
        request = json.loads(row)
        assert mode == "batch" and 0 < timeout < 4.2
        assert request["clock"]["rtt"] == 10
        outputs = w.model.batch(request["items"], request["catalog"])
        batches.append(set(outputs))
        if case == "clock_changed":
            w.clock.anchor = replace(w.clock.anchor, server=T - 34999)
        if case == "one_batch_timeout" and BTC in outputs:
            raise TimeoutError
        return outputs

    monkeypatch.setattr(deployment, "isolated", isolated)
    w.step(-35000, -4200)
    assert [len(batch) for batch in batches] == [22, 22]
    assert batches[0] | batches[1] == set(w.symbols)
    good = set(w.symbols)
    if case == "clock_changed":
        good.clear()
    if case == "one_batch_timeout":
        good = next(batch for batch in batches if BTC not in batch)
    w.assert_records(good, good)
