"""0.6.9 离线故障注入。纯行情和预测夹具，不加载用户账户或部署权重。"""

import time
from dataclasses import asdict
from threading import Lock
from types import SimpleNamespace

import pytest
from test_account import swap
from test_candle_preheat import ALT, MONTH, NAMES, SNAPSHOT, Feed, until
from test_demo_fifteen import Frozen, T

from autosali import demo_fifteen as fifteen
from autosali import demo_target_market as market
from autosali.okx import features
from autosali.okx.demo_clock import Anchor, ticks
from autosali.settings import Rejected
from autosali.updates import historical
from autosali.updates.replay_contract import batch_clock, issue
from autosali.updates.targets import SINGLE


class Ledger:
    def __init__(self):
        self.at = T - 4100
        self._state, self._view = {}, {}
        self.events = []
        self._binding = SimpleNamespace(
            api=SimpleNamespace(account_clock=self.timeline_ms, features=None)
        )

    def timeline_ms(self):
        return self.at

    def _save(self, *events, **changes):
        self.events.extend(events)
        self._state.update(changes)


def test_two_grids_39_month_end_page_scheduling(monkeypatch):
    """仅把单页工作换成确定性的 140 ms 配额消耗，不把调度测试当作行情吞吐。"""
    target = MONTH + 42150 * market.MINUTE
    names = [market.BTC, market.ETH] + [f"C{i}-USDT-SWAP" for i in range(2, 39)]
    products = [
        swap(s.split("-")[0], instFamily=s[:-5], uly=s[:-5], listTime="1600000000000")
        for s in names
    ]
    now = target - 50000
    feed = SimpleNamespace(specs=dict.fromkeys(names), account_clock=lambda: now)
    m = market.Market()
    calls = []
    lock = Lock()

    def charge(name):
        nonlocal now
        with lock:
            now += 140
            calls.append(name)

    def read(_, client, series, pages, spec, last):
        charge(series.symbol)
        width = market.PAGE * market.MINUTE
        slot = (series.next_open - series.month) // width
        series.next_open = min(last, series.month + (slot + 1) * width)
        series.bars.append({})
        return False

    def reference(_, name, *args, **kwargs):
        charge(name)
        return []

    monkeypatch.setattr(market, "_advance", read)
    monkeypatch.setattr(market, "market_rows", reference)
    monkeypatch.setattr(market, "frozen_request", lambda *args: {})

    def begin():
        feed.demo_catalog = feed.public_catalog = {"data": products, "received_ms": now}
        prices = {s: (1000 - i, 1, now) for i, s in enumerate(names)}
        m.begin(feed, prices, len(names), target, [names[-1]], SNAPSHOT)

    begin()
    m.thread.join(10)
    assert not m.thread.is_alive()
    assert names[-1] in m.ready and len(m.ready) < 39 and not m.failed
    assert any(name in m.served for name in names[-5:-1]) or len(m.served) > 10
    target += fifteen.STEP
    now = target - 885000
    begin()
    until(lambda: len(m.warm) == 39)
    assert now < target - market.MINUTE
    now = target - market.MINUTE
    m.thread.join(10)
    assert not m.thread.is_alive() and len(m.ready) == 39
    assert max(m.first_ready.values()) <= target - 10000
    assert 5500 <= len(calls) < 5650


def test_cache_replay_counts_and_relisting(tmp_path, monkeypatch):
    monkeypatch.setattr(features, "INTERVAL", 0)
    feed = Feed()
    original = feed.finish(feed.begin(market.Market(tmp_path)))
    (tmp_path / "public-1m-v1" / ALT / "1").write_bytes(b"bad")
    m = feed.begin(market.Market(tmp_path))
    assert feed.finish(m) == original
    assert m.pages[ALT].hits == 2
    assert m.pages[ALT].invalid == m.pages[ALT].refetched == 1
    four = feed.products[2]
    four["listTime"] = "1600000060000"
    feed.calls.clear()
    assert feed.finish(feed.begin(m)) == original
    assert len([n for n, _, _ in feed.calls if n == ALT]) == 3
    assert m.pages[ALT].hits == 0
    assert set(m.ready) == set(NAMES)


@pytest.mark.parametrize("offset", [-2000, -600, -250, -100, 100, 250, 600, 2000])
def test_worker_clock_same_window_as_host(monkeypatch, offset):
    wall = time.time_ns() // 1000000
    t = wall + offset + 4600
    origin = Anchor(ticks(), wall + offset, offset, 100)
    clock = batch_clock(asdict(origin))
    manifest = {
        "runtime": SINGLE,
        "valid_from_ms": t,
        "valid_until_ms": t + 1,
        "frozen_ms": t - 50000,
    }
    monkeypatch.setattr(historical, "Replay", lambda _: SimpleNamespace(predict=lambda *a, **k: {}))

    def run(when, clock):
        return issue(
            {"manifest.json": manifest},
            {"target_start_ms": when, "continuation": False},
            "d" * 64,
            clock=clock,
        )

    row = run(t, clock)
    assert t - 5000 <= row["inference_started_ms"] <= row["issued_at_ms"] < t
    # 即使墙钟已到达，往返区间覆盖截止点也不能签发。
    broad = batch_clock(asdict(origin) | {"rtt": 2000})
    with pytest.raises(Rejected):
        run(t, broad)
    with pytest.raises(ValueError, match="clock_expired"):
        batch_clock(asdict(origin) | {"midpoint": ticks() - 60000})
    with pytest.raises(ValueError, match="clock_jump"):
        batch_clock(asdict(origin) | {"offset": offset + 700})


@pytest.mark.parametrize(
    ("size", "late"), [(191, False), (192, False), (193, False), (300, False), (300, True)]
)
def test_issue_registration_and_full_search(size, late):
    model = Frozen()
    run = fifteen.Run(model, model.policy, 5, T - 30000)
    session = Ledger()
    names = [f"C{i}-USDT-SWAP" for i in range(size)]
    m = run.market
    m.target, m.total, m.catalog = T, size, {"digest": "c" * 64}
    m.candidates = dict.fromkeys(names, (100, 1, T - 20000))
    m.ready = {
        s: {
            "request": {
                "target_start_ms": T,
                "horizon_seconds": 900,
                "primary": {"symbol": s, "bars": [{"close": 100}]},
                "extrapolate": True,
                "instrument": {"ctVal": "0.01", "instId": s},
            }
        }
        for s in names
    }
    original = session._save

    def save(*events, **changes):
        original(*events, **changes)
        if late and events[0]["predictionKind"] == "strategy_intent":
            session.at = T

    session._save = save
    run._publish(session, SimpleNamespace(positions={}), T)
    run._progress(session._view, T, session.at)
    stats = session._view["fifteenOutcome"]
    assert stats["predicted"] == size and stats["batches"] == (size + 191) // 192
    assert stats["registered"] == (0 if late else size)
    assert set(run.registered) == set(run.round.decisions)
    assert stats["late"] is late
    assert {row["instId"] for row in session._view["fifteenRows"]} == set(names)
    if late:
        assert not run.display and not run.registered and not session._view["fifteenQueue"]
    else:
        assert all(
            not r["decisionUp"] or r["probabilityUp"] == "0.49"
            for r in session._view["fifteenRows"]
        )
    run.close()


def test_label_queue_isolated_missing_pending_and_finish(monkeypatch):
    session = Ledger()
    model = Frozen()
    run = session._fifteen = fifteen.Run(model, model.policy, 5, T + 100)
    session.at = T + 100

    def prior(k, end=T):
        return {
            "targetStart": end - fifteen.STEP,
            "targetEnd": end,
            "decisionId": str(k),
            "instId": f"C{k}-USDT-SWAP",
            "horizon_seconds": 900,
        }

    session._state.update(
        pending=True, fifteenDue=[prior(i) for i in range(39)] + [prior(39, T + fifteen.STEP)]
    )

    def read(features, row):
        if row["decisionId"] == "0":
            raise ValueError
        return {"kind": "forecast", **row}

    monkeypatch.setattr(fifteen, "label", read)
    for _ in range(12):
        run._label(session, session.at)
        until(lambda: all(f.done() for f in run.label_tasks.values()))
    assert len(session.events) == 38
    assert {r["decisionId"] for r in session._state["fifteenDue"]} == {"0", "39"}
    fifteen.finish_labels(session)
    assert len({e["decisionId"] for e in session.events}) == 40
    assert sum(e.get("labelMissing", False) for e in session.events) == 2
    assert not session._state["fifteenDue"]
    run.close()


def test_isolated_process_uses_host_anchor():
    """真实 -IBS 子进程仅复验时钟，不伪造为已签名的模型推理。"""
    import json
    import subprocess
    import sys
    from pathlib import Path

    source = Path(__file__).resolve().parents[1] / "src"
    anchor = Anchor(ticks(), time.time_ns() // 1000000 + 600, 600, 100)
    code = """
import json,sys
sys.path.insert(0,sys.argv[1])
from autosali.updates.replay_contract import batch_clock
clock=batch_clock(json.load(sys.stdin))
print(clock.now())
"""
    isolated = subprocess.run(
        [sys.executable, "-IBS", "-c", code, str(source)],
        cwd="/",
        env={},
        check=True,
        input=json.dumps(asdict(anchor)).encode(),
        capture_output=True,
        timeout=5,
    )
    assert anchor.server <= int(isolated.stdout) <= anchor.at(ticks())


def test_failed_scan_switches_target_without_claiming_old_result():
    from threading import Event

    session = Ledger()
    session._active = Event()
    session._active.set()
    session._closing = Event()
    model = Frozen()
    run = fifteen.Run(model, model.policy, 5, T - 30000)

    def unavailable():
        raise Rejected("清单不可核实")

    session._binding.api.three_market = unavailable
    session._view.update(
        fifteenTarget=T - fifteen.STEP,
        fifteenOutcome={"target": T - fifteen.STEP},
        fifteenReady=39,
        fifteenPoint={"instId": ALT},
        fifteenRows=[{}],
    )
    run._scan(session, T, T - 30000)
    assert session._view["fifteenOutcome"]["target"] == T - fifteen.STEP
    assert session._view["fifteenTarget"] == T and not session._view["fifteenRows"]
    assert session._view["fifteenReady"] == 0 and "fifteenPoint" not in session._view
    run.close()


@pytest.mark.parametrize("size", [39, 300])
def test_label_accounting_day_grid_with_one_missing_symbol(monkeypatch, size):
    """按每五秒调度，用立即完成的公开读取夹具检验整天队列的恒等式。"""
    from concurrent.futures import Future

    class Instant:
        def submit(self, fn, *args):
            task = Future()
            try:
                task.set_result(fn(*args))
            except ValueError as exc:
                task.set_exception(exc)
            return task

        def shutdown(self, **kwargs):
            pass

    def read(_, prior):
        if prior["instId"] == "C0-USDT-SWAP":
            raise ValueError
        return {"kind": "forecast", "decisionId": prior["decisionId"]}

    monkeypatch.setattr(fifteen, "label", read)
    model = Frozen()
    session = Ledger()
    run = fifteen.Run(model, model.policy, 5, MONTH)
    run.labels = Instant()
    for window in range(95):
        start = MONTH + window * fifteen.STEP
        end = start + fifteen.STEP
        run.next = model.capability.grid.next(end)
        session._state["fifteenDue"] = [
            {
                "instId": f"C{k}-USDT-SWAP",
                "decisionId": f"{window}-{k}",
                "targetStart": start,
                "targetEnd": end,
                "horizon_seconds": 900,
            }
            for k in range(size)
        ]
        for elapsed in range(0, 900000, 5000):
            session._state["pending"] = elapsed < 300000
            run._label(session, end + elapsed)
        assert not session._state["fifteenDue"]
    assert len(session.events) == len({e["decisionId"] for e in session.events}) == 95 * size
    assert sum(e.get("labelMissing", False) for e in session.events) == 95
    run.close()


class AdvancingWindow:
    """加速空闲退避，仍由采集器判断截止和每次派发。"""

    def __init__(self, feed, target):
        self.feed = feed
        self.target = target
        self.stopped = False

    def monotonic(self):
        return (self.feed.at - self.target + 900000) / 1000

    def wait(self, seconds):
        if self.feed.at >= self.target - 60000:
            self.feed.at += int(seconds * 1000)
        time.sleep(0.001)

    def is_set(self):
        return self.stopped

    def set(self):
        self.stopped = True


@pytest.mark.parametrize("fault", ["confirmation", "empty", "network", "shared", "target", "grid"])
def test_last_minute_retries_and_isolation(monkeypatch, fault):
    import test_candle_preheat as candles

    from autosali.okx.demo import DemoError

    names = [market.BTC, market.ETH, ALT]
    if fault == "confirmation":
        names += [f"C{i}-USDT-SWAP" for i in range(3, 44)]
    monkeypatch.setattr(candles, "NAMES", names)
    monkeypatch.setattr(features, "INTERVAL", 0)
    target = candles.T
    feed = Feed()
    feed.at = target - 130000
    m = market.Market()
    m.stop = AdvancingWindow(feed, target)
    monkeypatch.setattr(market, "time", m.stop)
    attempts = []

    def response(symbol, end, count, rows):
        if end != target - 60000:
            return
        elapsed = feed.at - end
        ref = (symbol, count) in market.REFERENCES.items()
        if (fault == "shared" and (not ref or symbol != market.ETH)) or (
            fault in ("grid", "target") and (ref or symbol != ALT)
        ):
            return
        attempts.append((elapsed, symbol, count))
        if fault == "grid":
            rows[0][1] = "0.000001"
            rows[0][8] = "0"
        elif fault in ("shared", "target") or elapsed < 12000:
            if fault == "empty":
                rows.clear()
            elif fault == "network":
                raise DemoError("timeout", "匿名行情暂缺")
            else:
                rows[0][8] = "0"

    feed.hook = response
    feed.begin(m, target, names)
    until(lambda: len(m.warm) == len(names))
    assert not m.ready
    feed.at = target - 60000
    ready = feed.finish(m)
    assert attempts and max(t for t, _, _ in attempts) < 50000
    if fault == "shared":
        assert set(ready) == {market.ETH}
        assert set(m.reference_failures) == {market.ETH}
        assert m.reference_blocked == {market.BTC, ALT} == set(m.failed)
        assert not m.page_failures
    elif fault in ("grid", "target"):
        assert set(ready) == {market.BTC, market.ETH}
        assert set(m.page_failures) == {ALT} == set(m.failed)
        assert not m.reference_failures and not m.reference_blocked
        if fault == "grid":
            assert len(attempts) == 4  # 无效网格不能因带未确认标志而延长重试
    else:
        assert set(ready) == set(names)
        assert not m.failed and not m.reference_failures and not m.page_failures
        assert all(
            target - 48000 <= row["prefix"]["ready"] <= target - 10000 for row in ready.values()
        )
        for name, count in market.REFERENCES.items():
            assert len([t for t, n, k in attempts if n == name and k == count]) > 4
