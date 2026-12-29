"""只用合成分钟、报价和受控时钟。测试不连接交易所。"""

import hashlib
import json
from contextlib import closing
from zipfile import ZipFile

import pytest
from test_provmo3m import BTC, clock, history, minute, quote, rows

from autosali import demo_three as three
from autosali.provmo3m import MINUTE, NS, PUBLIC, STEP, SWAPS
from autosali.provmo3m.__main__ import main
from autosali.provmo3m.audit import audit
from autosali.provmo3m.capture import Recorder
from autosali.provmo3m.export import interval, save, verify
from autosali.provmo3m.metrics import summary
from autosali.provmo3m.schedule import LAGGED, LEAD, Schedule, timing
from autosali.provmo3m.tape import GENERATED, GRID, Tape, database

DAY = "2026-12-28"
T = interval(DAY)
CUT = T - LEAD


@pytest.fixture
def journal(tmp_path, monkeypatch):
    monkeypatch.setattr("autosali.provmo3m.export.now", lambda: T + 100_000_000)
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
        tape = Tape(
            db, recorder.books, {}, clock=lambda: current[0], monotonic=lambda: clock(current[0])[1]
        )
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


def test_daily_archive_utc_and_as_of(journal, tmp_path, capsys):
    tape, _rec, current = journal
    seed(tape)
    issue(*journal)
    # 所有事件先于 UTC 零点，仍属于目标日。前一日不重复计算这个计划。
    early = tmp_path / "early.zip"
    assert save(tmp_path, DAY, early)["clock"]["onTime"] == 2
    assert audit(early, DAY)["clockAudit"]["pending"] == 2
    prior = tmp_path / "prior.zip"
    assert save(tmp_path, "2026-12-27", prior)["clock"]["recorded"] == 0
    mature(tape, current)
    path = tmp_path / "utc.zip"
    result = save(tmp_path, DAY, path)
    assert result["clock"]["completePairs"] == 2
    assert main(["audit", DAY, str(path)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] and report["checkedSamples"] == 2
    assert not report["trainingEligible"] and not report["independent"]
    a = report["clockAudit"]
    assert a["planned"] == 960 and a["unobserved"] == 958
    assert a["recorded"] == a["onTime"] == a["mature"] == a["completePairs"] == 2
    assert a["distinctTargets"] == a["completeTargets"] == 1 and len(a["groups"]) == 2
    assert a["pairedInputs"] == a["pairedMature"] == 1 and a["challengerPairs"] == 0
    assert a["latencyMs"]["generationFromTarget"]["p95"] == -LEAD + 1
    assert a["latencyMs"]["availabilityFromEnd"]["p50"] == 500
    assert {r["labelSpec"] for r in report["metrics"]} == {GRID}
    m = verify(path, DAY)
    assert {r["labelSpec"] for r in m["diagnosticMetrics"]} == {GENERATED}
    assert audit(path, DAY, CUT)["clockAudit"]["recorded"] == 0
    before = audit(path, DAY, T + STEP)
    assert before["clockAudit"]["pending"] == 2 and not before["metrics"]
    with pytest.raises(ValueError):
        audit(path, DAY, m["cutoffMs"] + 1)


def test_missing_then_delayed_revision(journal, tmp_path):
    tape, _rec, current = journal
    seed(tape)
    issue(*journal)
    current[0] = T + STEP + 120000
    with tape.db:
        tape.settle()
    missing = rows(tape.db, "label")[-2:]
    assert all(r["status"] == "missing" and r["labelUp"] is None and r["reason"] for r in missing)
    old = current[0]
    # 次日很晚才收到修订，也须能按事件 ID 追溯。
    current[0] += 90_000_000
    with tape.db:
        tape.bars(
            BTC,
            PUBLIC,
            [minute(T - MINUTE), minute(T + 2 * MINUTE, "105")],
            clock(current[0] - 1),
            clock(current[0]),
            "late",
        )
    path = tmp_path / "revised.zip"
    save(tmp_path, DAY, path)
    a = audit(path, DAY, old)
    b = audit(path, DAY)
    assert a["clockAudit"]["missing"] == 2 and not a["metrics"]
    assert b["clockAudit"]["completePairs"] == 1 and b["clockAudit"]["missing"] == 1
    assert rows(tape.db, "label")[-1]["revision"] >= 3


@pytest.mark.parametrize(
    "stream,kind,key,value",
    [
        ("events", "prediction", "pUp", 0.9),
        ("events", "candidate_input", "inputSha256", "0" * 64),
        ("events", "seal", "confirmedAtMs", T),
        ("events", "sample", "trainingEligible", True),
        ("labels", "label", "labelUp", True),
        ("market", "bar1m", "volume", "0"),
        ("market", "quote", "bidPx", "92"),
    ],
)
def test_semantic_audit_after_repacking(journal, tmp_path, stream, kind, key, value):
    tape, _, current = journal
    seed(tape)
    issue(*journal)
    mature(tape, current)
    path, edited = tmp_path / "pack.zip", tmp_path / "altered.zip"
    save(tmp_path, DAY, path)
    with ZipFile(path) as z:
        files = {k: z.read(k) for k in z.namelist()}
    content = next(k for k in files if k.endswith(stream + ".jsonl"))
    meta = next(k for k in files if k.endswith("manifest.json"))
    data = [json.loads(x) for x in files[content].splitlines()]
    next(r for r in data if r["type"] == kind and (kind != "label" or r["status"] == "mature"))[
        key
    ] = value
    files[content] = b"".join(json.dumps(r).encode() + b"\n" for r in data)
    m = json.loads(files[meta])
    member = next(r for r in m["files"] if r["path"] == stream + ".jsonl")
    member.update(bytes=len(files[content]), sha256=hashlib.sha256(files[content]).hexdigest())
    files[meta] = json.dumps(m).encode()
    with ZipFile(edited, "x") as z:
        for k, v in files.items():
            z.writestr(k, v)
    verify(edited, DAY)
    with pytest.raises(ValueError):
        audit(edited, DAY)


def test_exclude_late_missing_receipt_legacy_and_duplicates(journal):
    tape, _, current = journal
    seed(tape)
    issue(*journal, when=T)
    mature(tape, current)
    records = [json.loads(x[0]) for x in tape.db.execute("SELECT body FROM event ORDER BY rowid")]

    def report(data):
        return summary(data, T, current[0])

    m = report(records)
    assert m["clockAudit"]["late"] == 2 and m["clockAudit"]["mature"] == 2 and not m["metrics"]
    a = report([r for r in records if r["type"] != "seal"])
    assert a["clockAudit"]["unsealed"] == 2 and not a["metrics"]
    legacy = report([dict(r, clockContract=None) for r in records])
    assert legacy["clockAudit"]["legacy"] == 2 and not legacy["metrics"]
    repeated = [
        dict(r, sampleId="again") for r in records if r["instId"] == BTC and "sampleId" in r
    ]
    b = report(records + repeated)["clockAudit"]
    assert b["duplicates"] == 1 and b["attempted"] == 3 and b["recorded"] == 2


def test_worker_issues_at_cutoff_without_waiting_for_target(journal, monkeypatch, tmp_path):
    from autosali.provmo3m import capture, evidence

    tape, recorder, current = journal
    current[0] = CUT - 500

    class NoNetwork:
        def __init__(self, **kwargs):
            pass

        def start(self):
            pass

    def advance(_):
        current[0] += 500
        if current[0] > CUT:
            recorder.close()

    monkeypatch.setattr(capture, "Thread", NoNetwork)
    monkeypatch.setattr(recorder.done, "wait", advance)
    monkeypatch.setattr(capture, "now", lambda: current[0])
    monkeypatch.setattr(capture, "clocks", lambda: clock(current[0]))
    monkeypatch.setattr(evidence, "clocks", capture.clocks)
    monkeypatch.setattr(capture, "Tape", lambda *args, **kwargs: tape)
    recorder.enqueue("clock", recorder.clock_value.copy())
    for sym in SWAPS:
        candles = [minute(T - i * MINUTE) for i in range(2, 63)]
        recorder.enqueue("bars", sym, candles, clock(CUT - 600), "public")
    recorder.enqueue("startup")
    recorder.collect(tape.db)
    assert not recorder.dropped and not recorder.writes and not recorder.issue
    assert [r["trigger"] for r in rows(tape.db, "sample")] == ["startup"] * 2 + ["grid"] * 2
    assert [r["generatedAtMs"] for r in rows(tape.db, "prediction")] == [CUT - 500] * 2 + [CUT] * 2
    assert len(rows(tape.db, "seal")) == 4
    assert len(rows(tape.db, "plan")) == 2 and current[0] < T
    path = tmp_path / "worker.zip"
    save(tmp_path, DAY, path)
    assert audit(path, DAY)["clockAudit"]["onTime"] == 2


@pytest.mark.parametrize("problem", ["stale_start", "stale_end", "disconnect"])
def test_generated_quote_checks_both_ends_and_session(journal, problem):
    tape, rec, current = journal
    seed(tape)
    current[0] = CUT + 3
    quote(tape.books, BTC, current[0], age=2001 if problem == "stale_start" else 100)
    Schedule(CUT - 500).issue(tape, rec, current[0])
    current[0] += STEP
    if problem == "disconnect":
        tape.books.reset(SWAPS, (current[0] - 2000) * NS)
    quote(tape.books, BTC, current[0], seq=2, age=2001 if problem == "stale_end" else 100)
    with tape.db:
        tape.settle()
    last = [
        r for r in rows(tape.db, "label") if r["instId"] == BTC and r["labelSpec"] == GENERATED
    ][-1]
    assert last["status"] == ("invalid" if problem == "disconnect" else "missing")
    assert last["labelUp"] is None and last["reason"]


def test_wall_change_during_commit_excludes_seal(journal):
    tape, _, current = journal
    seed(tape)

    def change(statement):
        if statement == "COMMIT":
            tape.monotonic = lambda: clock(current[0] + 101)[1]

    tape.db.set_trace_callback(change)
    issue(*journal)
    assert all(s["clockReversed"] for s in rows(tape.db, "seal"))
    records = [json.loads(x[0]) for x in tape.db.execute("SELECT body FROM event ORDER BY rowid")]
    counts = summary(records, T, T)["clockAudit"]
    assert counts["invalidClock"] == 2 and counts["onTime"] == 0


def test_research_component_is_isolated_from_both_sealed_predictions(journal, tmp_path):
    from test_components import snapshot

    tape, rec, current = journal
    tape.component = snapshot()
    seed(tape)
    issue(tape, rec, current)
    predictions = rows(tape.db, "prediction")
    side = [r for r in rows(tape.db, "health") if r["status"] == "component_shadow"]
    assert len(predictions) == len(side) == len(rows(tape.db, "seal")) == 2
    assert {r["sampleId"] for r in side} == {r["sampleId"] for r in predictions}
    for r in side:
        assert r["component"]["horizonSeconds"] == 180 and len(r["barIds"]) == 31
        assert not r["component"]["executionEnabled"] and not r["component"]["trainingEligible"]
        assert r["cutoffMs"] <= r["generatedAtMs"] < r["scheduledAtMs"]
    assert all("component" not in r and "shadow02" not in r for r in predictions)
    mature(tape, current)
    path = tmp_path / "offline.zip"
    save(tmp_path, DAY, path)
    assert audit(path, DAY)["clockAudit"]["onTime"] == 2


@pytest.mark.parametrize("extended", [True, False])
def test_component_61_31_requires_both_legs_within_cutoff(journal, extended):
    from test_components import extended_snapshot

    tape, rec, current = journal
    tape.component = extended_snapshot()
    seed(tape, long=extended)
    issue(tape, rec, current)
    side = [r for r in rows(tape.db, "health") if r["status"].startswith("component_")]
    assert len(side) == 1 and len(rows(tape.db, "prediction")) == 2
    if extended:
        assert side[0]["status"] == "component_shadow"
        assert side[0]["symbol"] == BTC and len(side[0]["barIds"]) == 61
        assert len(side[0]["ethBarIds"]) == 31
    else:
        assert side[0]["status"] == "component_input_gap" and "component" not in side[0]
