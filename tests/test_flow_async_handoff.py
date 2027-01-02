"""真实线程、隔离模拟账户与虚拟时钟。只替代外部行情、模型材料及历史风险样本。"""

from decimal import Decimal
from threading import Event, Lock, current_thread
from types import SimpleNamespace as NS

import pytest
from test_demo_modules import STEP, fixture
from test_explore_host import clock, exchange, host, market, venues  # noqa: F401

from autosali.abi import flow_runtime
from autosali.abi.flow_receipts import ReceiptStore, Roster
from autosali.abi.flow_session import PairSession
from autosali.demo_session import exploration
from autosali.flow_directional import journal
from autosali.flow_market import FlowMarket
from autosali.settings import Rejected
from autosali.updates.payload import sha


@pytest.mark.postgres
@pytest.mark.parametrize("host", ["levels"], indirect=True)
@pytest.mark.parametrize(
    "case",
    [
        "before",
        "after",
        "timeout",
        "unknown",
        "next",
        "new_signal",
        "waiting",
        "frozen",
        "unknown_after",
    ],
)
def test_async_handoff(host, venues, clock, case, tmp_path, monkeypatch):  # noqa: F811
    session, run = host.session, host.run
    original = host.tick(0)
    names = tuple(sorted(original))
    bad = names[0]
    target = run.bounded.target + STEP
    clock[0] = target - 15000
    session._view["pairManifest"] = host.mat.digest
    session._state["bookContract"] = exploration.CONTRACT
    session._proofs, session._receipt_faults = {}, {}
    session._read_account = host.account
    session._account = lambda account: None
    session.snapshot = lambda: None
    feed = run.market
    started, begin, sampled, resume, finished = (Event() for _ in range(5))
    trace, errors = [], []

    def mark(stage, count):
        trace.append((stage, clock[0] - target, count, current_thread().name))

    def until(_):
        finished.set()
        m._stop.wait(10)

    feed.sync, feed.until, feed.requests = feed.clock, until, 0
    m = FlowMarket.__new__(FlowMarket)
    waiting = Event()

    class Ready(Event):
        def wait(self, timeout=None):
            waiting.set()
            return super().wait(timeout)

    m._stop, m._lock, m._journal_ready = Event(), Lock(), Ready()
    m._thread = m._journal = m._last_round = None
    m._feed, m.materials = feed, host.mat
    m._status = {"mature": 96, "pool": 4, "ready": 4, "reason": "fixture"}
    m._price = (0, {}, None)
    run.market = m

    # 仅隔离输入。实际登记写入临时目录，保留原时间、预测摘要与消费检查。
    mat = host.mat
    mat.members, mat.first_replay_ms, mat.drift = {}, target - STEP, b"fixture"
    mat.entries[2].update(version="example", revision=1)
    rows, marks = fixture(
        1, 5, t=target, names=names, raw=True, capacity=None if case == "new_signal" else {bad: 1}
    )
    window = NS(digest=sha(b"input"), target_ms=target, rank_ids=names)
    pair = m._pair = PairSession.__new__(PairSession)
    pair._lock, pair._last, pair._published = Lock(), 0, None
    pair.materials, pair.clock = mat, feed.clock
    pair.kernel = NS(compute=lambda *args: rows)
    pair.store = ReceiptStore(
        tmp_path,
        materials=mat,
        clock=feed.clock,
        roster=lambda t: Roster(t, window.digest, names, t - 15000, 0, False),
        forecasts=lambda _: (),
        labels=None,
    )
    monkeypatch.setattr(ReceiptStore, "_profile", lambda self, t: sha(b"fixture"))
    monkeypatch.setattr(flow_runtime, "operators", lambda kernel: None)
    monkeypatch.setattr(flow_runtime, "prepare", lambda *args, **kw: window)
    monkeypatch.setattr(flow_runtime, "_advance", lambda *args: (marks, b"{}"))
    anchor = NS(
        input_sha256=flow_runtime.risk_key(mat, window), observed_ms=target - 5000, uncertainty_ms=0
    )

    def barrier():
        sampled.set()
        assert resume.wait(5)

    def receipts(*args, **kwargs):
        if case != "frozen":
            barrier()
        return NS(anchors=lambda *args: anchor)

    def check(**kwargs):
        if case == "frozen" and not sampled.is_set():
            barrier()
        return NS(anchors=anchor, checked_ms=clock[0], clock_uncertainty_ms=0)

    read = m._issue_journal

    def sample(t):
        prior = read(t)
        mark("sample", len(prior.positions))
        return prior

    verify = m._before_evaluation

    def freeze(prior):
        current = verify(prior)
        mark("freeze", len(current.positions))
        return current

    m._before_evaluation = freeze
    m._issue_journal = sample
    monkeypatch.setattr(ReceiptStore, "receipts", receipts)
    monkeypatch.setattr(flow_runtime.local_risk, "check", check)

    def slot(t):
        try:
            assert current_thread() is m._thread and t == target
            started.set()
            assert begin.wait(5)
            packet = {
                "target_ms": t,
                "issued_ms": clock[0],
                "received_ms": t - 50000,
                "ready_ms": t - 20000,
                "uncertainty_ms": 0,
            }
            proof = {"expected_history": sha(b"h"), "expected_keys": sha(b"k")}
            pin = pair.record(packet, **proof)
            state = b"{}"
            pair.advance(t, pin, state, sha(state))
            mark("record", len(names))
            if case == "timeout":
                clock[0] = t - 1100
            m._publish(
                t, packet, proof, state, sha(state), {}, pin, {}, dict.fromkeys(names, Decimal(1))
            )
            expected = original if case == "frozen" else {s: original[s] for s in names[1:]}
            assert pair.published.journal_pin == sha(journal(expected).checkpoint())
            mark("issue", len(expected))
        except Exception as exc:
            errors.append(exc)
            raise

    def reduce_and_settle():
        session._save(leg=bad, reserve=original[bad]["reserve"] | {"normal": "55"})
        session._portfolio_tick()
        assert session._state["book"][bad]["pending"]["state"] == "accepted"
        mark("reduce", 4)
        if case in ("unknown", "unknown_after"):
            run.api._unresolved_ids.add("other-unresolved")
            run.api._unknown = True
        if case not in ("timeout", "waiting"):
            clock[0] += 300
            session._portfolio_tick()
            assert len(session._state["book"]) == 3
            mark("settle", 3)

    m._slot = slot
    try:
        run.poll(session)
        assert started.wait(5)
        if case not in ("after", "frozen", "unknown_after"):
            clock[0] = target - 8000
            reduce_and_settle()
        clock[0] = target - 5000
        begin.set()
        if case in ("unknown", "timeout"):
            assert finished.wait(7)
            assert (
                len(errors) == 1
                and isinstance(errors[0], Rejected)
                and "库存复核" in str(errors[0])
            )
            assert pair.published is None and not sampled.is_set() and len(venues.posts) == 5
            mark("blocked", len(session._state["book"]))
            return
        if case == "waiting":
            assert waiting.wait(5), errors
            clock[0] = target - 4300
            session._portfolio_tick()
            assert len(session._state["book"]) == 3
            mark("settle", 3)
        assert sampled.wait(5), errors
        if case in ("after", "frozen", "unknown_after"):
            clock[0] = target - 4000
            reduce_and_settle()
        clock[0] = target - 3000
        resume.set()
        assert finished.wait(5)
        if case == "unknown_after":
            assert (
                len(errors) == 1
                and isinstance(errors[0], Rejected)
                and "库存复核" in str(errors[0])
            )
            assert pair.published is None and len(venues.posts) == 5
            mark("blocked", 3)
            return
        assert not errors, errors
        issued = pair.published
        assert issued is not None
        clock[0] = target
        session._portfolio_tick()
        held = session._state["book"]
        mark("renew", sum(x["holding"]["exitAt"] == target + STEP for x in held.values()))
        if case == "frozen":
            assert issued.journal_pin != sha(
                journal({s: original[s] for s in names[1:]}).checkpoint()
            )
            assert len(venues.posts) == 8 and all(x["pending"] for x in held.values())
            assert pair.published is issued, "旧摘要不应交给一次性消费接口"
            return
        assert pair.published is None
        assert len(held) == 3 and all(
            x["holding"]["exitAt"] == target + STEP for x in held.values()
        )
        session._portfolio_tick()
        if case == "new_signal":
            assert len(venues.posts) == 6
            assert venues.posts[-1][1]["instId"] == bad and not venues.posts[-1][1]["reduceOnly"]
            mark("new_signal", 1)
            return
        assert len(venues.posts) == 5
        if case == "next":
            clock[0] += STEP
            session._portfolio_tick()
            assert m.published is None and len(venues.posts) == 8
            mark("expired", 0)
    finally:
        begin.set()
        resume.set()
        m.close()
        m._thread.join(5)
        assert not m._thread.is_alive()
        print(case, trace, errors)
        assert all(
            body["reduceOnly"] for _, body in venues.posts[4 : 5 if case == "new_signal" else None]
        )
