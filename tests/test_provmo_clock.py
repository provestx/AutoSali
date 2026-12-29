"""只用合成分钟、报价和受控时钟。测试不连接交易所。"""

from contextlib import closing

import pytest
from test_provmo3m import BTC, clock, history, minute, quote, rows

from autosali import demo_three as three
from autosali.provmo3m import MINUTE, NS, PUBLIC, STEP, SWAPS
from autosali.provmo3m.capture import Recorder
from autosali.provmo3m.export import interval
from autosali.provmo3m.schedule import LAGGED, LEAD, Schedule, timing
from autosali.provmo3m.tape import GENERATED, GRID, Tape, database

DAY = "2026-12-28"
T = interval(DAY)
CUT = T - LEAD


@pytest.fixture
def journal(tmp_path, monkeypatch):
    current = [CUT - 1]
    recorder = Recorder(tmp_path, {})
    recorder.clock_value = {
        "offsetMs": 10,
        "uncertaintyMs": 40,
        "sampledAtMs": CUT - 1000,
        "readyUtcNs": str((CUT - 500) * NS),
    }
    monkeypatch.setattr(three, "score", lambda *args: (0.5, -0.2))
    with closing(database(tmp_path, True)) as db:
        tape = Tape(db, recorder.books, {}, clock=lambda: current[0])
        yield tape, recorder, current


def seed(tape, *, long=True):
    with tape.db:
        for sym in SWAPS:
            raw = history(T - MINUTE)
            if sym == BTC and long:
                raw += [minute(T - i * MINUTE) for i in range(33, 63)]
            tape.bars(sym, PUBLIC, raw, clock(CUT - 30), clock(CUT - 1), "fixture")


def issue(tape, recorder, current, when=CUT + 1):
    schedule = Schedule(CUT - 3000)
    schedule.issue(tape, recorder, CUT - 1)
    assert not rows(tape.db, "plan")
    current[0] = when
    for sym in SWAPS:
        quote(tape.books, sym, when)
    schedule.issue(tape, recorder, when)
    assert schedule.target == T + STEP
    return schedule


def mature(tape, current):
    current[0] = T + STEP + 500
    with tape.db:
        for sym in SWAPS:
            quote(tape.books, sym, CUT + 1 + STEP, seq=2, delta=1)
            tape.bars(
                sym,
                PUBLIC,
                [minute(T - MINUTE), minute(T + 2 * MINUTE)],
                clock(current[0] - 10),
                clock(current[0]),
                "fixture",
            )
        tape.settle()


def test_frozen_cutoff_and_candidate(journal):
    tape, rec, current = journal
    seed(tape)
    db = tape.db
    current[0] = CUT
    with db:
        # 截止时刻的修订可见，晚 1 纳秒的修订、旧客户端的输入不可见。
        ready, mono = clock(CUT)
        for px, shift in (("102", 0), ("103", 1)):
            tape.bars(
                BTC,
                PUBLIC,
                [minute(T - 2 * MINUTE, px)],
                clock(CUT - 5),
                (ready + shift, mono + shift),
                "rev",
            )
        tape.bars(
            BTC,
            PUBLIC,
            [minute(T - 2 * MINUTE, "104")],
            clock(CUT - 5),
            clock(CUT),
            "native",
            "native_rest",
        )
    issue(*journal)
    Schedule(CUT - 100).issue(tape, rec, CUT + 2)
    assert len(rows(db, "plan")) == len(rows(db, "prediction")) == len(rows(db, "seal")) == 2
    s, p, seal = [rows(db, kind)[0] for kind in ("sample", "prediction", "seal")]
    assert timing(s, p, seal) == "on_time" and s["inputCloses"][-1] == "102"
    assert s["inputVersion"] == LAGGED and s["cutoffMs"] == CUT
    assert p["independentDirection"] is None and p["probabilityClass"] == "up"
    assert p["trainingEligible"] is p["independent"] is False
    assert seal["confirmedAtMs"] == seal["sealedAtMs"] < T
    [c] = rows(db, "candidate_input")
    assert c["status"] == "ready" and not c["inferencePerformed"]
    assert c["legs"][BTC]["barIds"][-31:] == s["barIds"]
    assert [c["legs"][sym]["count"] for sym in SWAPS] == [61, 31]
    assert c["inputEndExclusiveMs"] == T - MINUTE
    mature(tape, current)
    final = {r["labelSpec"]: r for r in rows(db, "label")}
    assert final[GRID]["isFlat"] and not final[GRID]["labelUp"]
    assert final[GENERATED]["labelUp"] and final[GENERATED]["targetStartMs"] == CUT + 1


@pytest.mark.parametrize("delay", [0, 1, 30000])
def test_only_actual_commit_can_be_on_time(journal, delay):
    tape, _, current = journal
    seed(tape, long=False)

    def transition(statement):
        if statement == "COMMIT":
            current[0] = T + delay

    tape.db.set_trace_callback(transition)
    issue(*journal)
    s, p, seal = [rows(tape.db, kind)[0] for kind in ("sample", "prediction", "seal")]
    assert p["generatedAtMs"] < T and seal["sealedAtMs"] == T + delay
    assert timing(s, p, seal) == "late"
    assert timing(s, p, None) == "unsealed"
    assert timing(s, p, dict(seal, clockReversed=True)) == "invalid_clock"
    assert rows(tape.db, "candidate_input")[0]["reason"] == "warmup"


def test_clock_gap_start_and_rollback(journal):
    tape, rec, current = journal
    seed(tape)
    db = tape.db
    current[0] = CUT + 1
    with pytest.raises(RuntimeError), tape.batch():
        tape.grid(BTC, T)
        raise RuntimeError
    assert not any(rows(db, k) for k in ("plan", "seal", "prediction"))
    Schedule(CUT + 1).issue(tape, rec, CUT + 1)
    assert {r["reason"] for r in rows(db, "plan")} == {"started_after_cutoff"}
    current[0] = T + 2 * STEP
    Schedule(T).issue(tape, rec, current[0])
    assert rows(db, "sample")[-1]["reason"] == "scheduler_gap"
    Schedule(current[0]).issue(tape, rec, current[0])
    assert len(rows(db, "plan")) == 4 and not rows(db, "prediction")
    with tape.batch():
        tape.grid(BTC, current[0], trigger="startup", failed="clock")
    assert len(rows(db, "plan")) == 4 and rows(db, "sample")[-1]["trigger"] == "startup"


@pytest.mark.parametrize("reason", ["model_unavailable", "zero_volume", "clock", "missing_bar"])
def test_unavailable_inputs_never_silently_drop_a_plan(journal, reason):
    tape, rec, _ = journal
    if reason == "missing_bar":
        with tape.db:
            tape.bars(BTC, PUBLIC, history(T - MINUTE)[1:], clock(CUT - 10), clock(CUT - 1), "xx")
    else:
        seed(tape)
    if reason == "clock":
        rec.clock_value["readyUtcNs"] = str(CUT * NS + 1)
    if reason == "model_unavailable":
        tape.model = None
    if reason == "zero_volume":
        r = minute(T - 3 * MINUTE)
        r[5] = "0"
        with tape.db:
            tape.bars(BTC, PUBLIC, [r], clock(CUT - 10), clock(CUT - 1), "x")
    issue(*journal)
    assert rows(tape.db, "plan")[0]["reason"] == rows(tape.db, "sample")[0]["reason"] == reason
    assert all(p["instId"] != BTC for p in rows(tape.db, "prediction"))
