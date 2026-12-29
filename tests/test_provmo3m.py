"""合成回放和旁路的入口验收。时钟、行情和执行均不使用在线账户。"""

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from decimal import Decimal as D
from types import SimpleNamespace
from zipfile import ZipFile

import httpx
import pytest

from autosali import demo_three as three
from autosali.okx.wire import ReceivedCandles
from autosali.provmo3m import MINUTE, NS, PRODUCTS, PUBLIC, ROOT, STEP, SWAPS, dayof, digest
from autosali.provmo3m.bridge import Bridge
from autosali.provmo3m.capture import Recorder, public
from autosali.provmo3m.evidence import Books, basis, outcome, pair
from autosali.provmo3m.export import ingest, interval, save, verify
from autosali.provmo3m.schedule import LEAD
from autosali.provmo3m.tape import FIELDS, GENERATED, GRID, Tape, database

T = interval("2026-12-28") - STEP
BTC, ETH = SWAPS


def clock(ms):
    return ms * NS, (ms - 10000000) * NS


def minute(t, px="100"):
    return [str(t), "100", "120", "80", px, "2.30", "1", "100", "1"]


def history(end):
    return [minute(end - i * MINUTE) for i in range(1, 32)]


def quote(b, s, g, seq=1, delta=D(0), *, age=100, lag=0, conn="fixture"):
    x = D(100) + delta
    item = {
        "ts": str(g - age),
        "seqId": seq,
        "asks": [[str(x + D(".01")), "2"]],
        "bids": [[str(x - D(".01")), "1"]],
    }
    return b.add(s, item, conn, clock(g - age), clock(g - lag))


def rows(db, kind):
    return [
        json.loads(x[0])
        for x in db.execute("SELECT body FROM event WHERE kind=? ORDER BY rowid", (kind,))
    ]


@pytest.mark.parametrize("n,why", [(143, "history"), (144, None), (180, None)])
def test_history(n, why):
    points = [D(".01") * (-1) ** i for i in range(n)] + [None] * (180 - n) + [D(1)]
    assert basis(points, False)["fallbackReason"] == why
    if not why:
        assert basis(points, False)["basisZ"] == 4
    assert basis(points, True)["fallbackReason"] == "continuity"
    assert basis(points[:-1] + [None], False)["fallbackReason"] == "current"
    assert basis([D(".009") * (-1) ** i for i in range(181)], False)["fallbackReason"] == "sigma"


def test_books_as_seen():
    b = Books()
    quote(b, BTC, T, age=2000)
    quote(b, "BTC-USDT", T, age=1000)
    a = b.at(BTC, T)
    assert a["snapshotValid"] and pair(a, b.at("BTC-USDT", T)) == 0
    assert b.at(BTC, T + 1)["invalidReason"] == "stale"
    quote(b, "BTC-USDT", T, seq=2, age=999)
    assert pair(a, b.at("BTC-USDT", T)) is None
    quote(b, BTC, T + 1, seq=2, delta=1)
    assert b.at(BTC, T)["askPx"] == a["askPx"]
    assert quote(b, BTC, T + 2, seq=1)
    assert b.interrupted(BTC, T + 3)
    b.reset(PRODUCTS, T * NS)
    assert not b.at(BTC, T + 1)["snapshotValid"]
    quote(b, BTC, T + 3, seq=1, age=10, lag=11)
    assert b.at(BTC, T + 3)["invalidReason"] == "clock"
    assert outcome("100.00", "100") == {"returnBps": 0, "labelUp": False, "isFlat": True}


def populate(db, model):
    current = [T - LEAD - STEP - 3000]
    b = Books()
    tape = Tape(db, b, model, clock=lambda: current[0], source="replay", mode="replay")
    tape.health("start", fixture=True, packageSha256=three.PIN)
    current[0] += 1000
    tape.health("disconnect")
    b.reset(PRODUCTS, current[0] * NS)
    current[0] += 1000
    tape.health("connected")
    for i in range(181):
        current[0] = g = T - LEAD - STEP + i * 1000
        for s in PRODUCTS:
            quote(b, s, g, seq=i, delta=D(".01") * (i % 3) if s in SWAPS else 0)
        tape.quotes(g)
        if i == 179:
            tape.bars(BTC, "replay", history(T - MINUTE), clock(g - 100), clock(g), "fixture")
    current[0] = T + 123
    quote(b, BTC, current[0], seq=181)
    a, pid = tape.grid(BTC, T)
    assert (
        a["status"] == "ok"
        and a["inputStartMs"] == T - 32 * MINUTE
        and a["inputEndExclusiveMs"] == T - MINUTE
    )
    assert a["validHistoryN"] == 180 and not a["fallback"]
    assert a["inputSha256"] == digest({k: a[k] for k in FIELDS})
    assert a["generatedAtMs"] == T + 123
    assert tape.grid(ETH, T)[0]["status"] == "skipped"
    assert tape.grid(BTC, T) is None
    current[0] += 1
    tape.put(
        "decision",
        BTC,
        sampleId=a["sampleId"],
        predictionId=pid,
        decisionAtMs=current[0],
        side="flat",
        comparisonSide="flat",
        reasonCodes=["fixture_no_signal"],
        riskGate="not_submitted",
        action="skip",
        thresholdBps=10,
        costSpec="fixture",
        strategyVersion="fixture",
        grossEdgeBps=None,
        estimatedFeeBps=None,
        spreadCostBps=None,
        slippageBps=None,
        fundingCostBps=None,
        totalCostBps=None,
        netEdgeBps=None,
    )
    current[0] = T + 2000
    tape.bars(
        BTC,
        "replay",
        [minute(T - MINUTE), minute(T - 2 * MINUTE, "101")],
        clock(T + 1000),
        clock(T + 2000),
        "fixture",
    )
    assert rows(db, "sample")[0] == a and rows(db, "prediction")[0]["predictionId"] == pid
    current[0] = T + STEP + 1200
    quote(b, BTC, T + STEP + 115, seq=999, delta=D(1))
    quote(b, BTC, T + STEP + 124, seq=1000, delta=D(2))
    tape.bars(
        BTC,
        "replay",
        [minute(T + 2 * MINUTE)],
        clock(T + STEP + 1000),
        clock(current[0]),
        "fixture",
    )
    tape.settle()
    labels = {x["labelSpec"]: x for x in rows(db, "label")}
    assert (
        labels[GENERATED]["endPx"] == "101.00"
        and labels[GENERATED]["targetEndMs"] == T + STEP + 123
    )
    assert labels[GRID]["isFlat"] and not labels[GRID]["labelUp"]
    assert labels[GRID]["startPx"] == "100" and labels[GRID]["availableAtMs"] >= T + STEP
    current[0] += 100
    tape.bars(
        BTC,
        "replay",
        [minute(T + 2 * MINUTE, "102")],
        clock(current[0] - 1),
        clock(current[0]),
        "fixture",
    )
    last = rows(db, "label")[-1]
    assert (
        last["supersedes"] == labels[GRID]["eventId"] and last["revision"] == 3 and last["labelUp"]
    )
    tape.health("disconnect")
    b.reset(PRODUCTS, current[0] * NS)
    tape.health("connected")
    tape.health("stop")
    db.commit()


def test_pack_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(three, "score", lambda *args: (0.5, 0))
    with closing(database(tmp_path, True)) as db:
        populate(db, {})
        pred = rows(db, "prediction")
        assert pred[0]["probabilityClass"] == "up" and pred[0]["direction"] == "up"
        assert len(pred) == 1
    day = dayof(T)
    dest = tmp_path / "study.zip"
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-m", "autosali.provmo3m", "export", day, str(dest)],
        env={"AUTOSALI_HOME": str(tmp_path)},
        capture_output=True,
        check=True,
    )
    assert json.loads(result.stdout)["samples"] == 2
    m = verify(dest, day)
    assert m["coverage"][BTC]["validPairs"] == 1 and m["coverage"][ETH]["skipped"] == 1
    assert m["coverage"][BTC]["planned"] == 480 and m["coverage"][BTC]["downtime"] == 479
    assert m["coverage"][BTC]["maturityRate"] == 1 and m["pendingLabels"] == 0
    assert dest.stat().st_mode & 0o077 == 0
    with closing(sqlite3.connect(":memory:")) as db:
        assert ingest(dest, day, db) > 720
        assert ingest(dest, day, db) == 0
        db.execute("UPDATE imported SET body=x'00'")
        with pytest.raises(ValueError, match="冲突"):
            ingest(dest, day, db)
    with pytest.raises(ValueError):
        save(tmp_path, day, dest)
    again = save(tmp_path, day, tmp_path / "again.zip")
    assert again["revision"] == 2


def test_native(tmp_path, monkeypatch):
    t = T + 250
    raw = ReceivedCandles(history(T), clock(t - 50))
    monkeypatch.setattr(three, "now_ms", lambda: t + 1)
    monkeypatch.setattr(three.time, "time_ns", lambda: t * NS)
    monkeypatch.setattr(three.time, "monotonic_ns", lambda: clock(t)[1])
    monkeypatch.setattr(three, "score", lambda *args: (0.49, -0.2))
    queue = Recorder(tmp_path, {})
    api = SimpleNamespace(
        features=SimpleNamespace(specs={}),
        research_minutes=lambda *_: (raw, t),
        _research_record=queue,
    )
    row, _ = three.assess(api, {}, BTC, T, None, False)
    assert row["probabilityUp"] == "0.4900000000000000"
    fields = {
        "decisionId": "private-decision",
        "instId": BTC,
        "ordId": "private-order",
        "clOrdId": "private-client",
        "secret": "SENSITIVE",
    }
    row.update(**fields, side="flat", comparisonSide="flat", scanAt=T + 10)
    queue.events(
        [
            row,
            dict(kind="order", state="accepted", side="buy", **fields),
            dict(kind="order", state="rejected", side="buy", **fields),
            dict(
                kind="fill",
                side="sell",
                fee="-0.001",
                fillTime=t,
                tradeId="private-trade",
                **fields,
            ),
            {"kind": "account", "equity": "5487", "positions": []},
        ],
        t + 2,
    )
    with closing(database(tmp_path, True)) as db:
        tape = Tape(db, queue.books, {}, clock=lambda: t + 3)
        bridge = Bridge(tape)
        with db:
            while not queue.q.empty():
                queue.consume(tape, bridge, queue.q.get())
        a = rows(db, "sample")[0]
        assert (
            a["inputSpec"] == "native"
            and a["inputEndExclusiveMs"] == T
            and a["trigger"] == "startup"
        )
        assert len(a["barIds"]) == 31 and rows(db, "prediction")[0]["direction"] == "non_up"
        assert (
            rows(db, "decision")[0]["side"] == "flat"
            and rows(db, "decision")[1]["action"] == "reject"
        )
    monkeypatch.undo()
    dest = tmp_path / "test.zip"
    save(tmp_path, dayof(T), dest)
    with ZipFile(dest) as z:
        assert not any("demo.jsonl" in x for x in z.namelist())
        data = b"".join(z.read(x) for x in z.namelist())
    local = (tmp_path / ROOT / dayof(T) / "demo.jsonl").read_bytes()
    assert b'"fee":"-0.001"' in local and b'"fee"' not in data
    for value in (b"private-", b"SENSITIVE", b'"equity"', b'"ordId"', b'"clOrdId"'):
        assert value not in data + local


def test_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(three, "score", lambda *args: (0.5, 0))
    with closing(database(tmp_path, True)) as db:
        a = Tape(db, Books(), {}, clock=lambda: T + 82)
        a.bars(ETH, PUBLIC, history(T - MINUTE), clock(T - LEAD - 450), clock(T - LEAD - 400), "x")
        a.grid(ETH, T)
        db.commit()
    with closing(database(tmp_path, True)) as db:
        b = Tape(db, Books(), {}, clock=lambda: T + STEP + 450)
        assert a.sid != b.sid and b.grid(ETH, T) is None
        b.bars(
            ETH,
            PUBLIC,
            [minute(T - MINUTE), minute(T + 2 * MINUTE)],
            clock(T + STEP + 25),
            clock(T + STEP + 100),
            "y",
        )
        b.settle()
        final = {r["labelSpec"]: r for r in rows(db, "label")}
        assert final[GRID]["status"] == "mature" and final[GRID]["availableAtMs"] == T + STEP + 450
        assert final[GENERATED]["status"] == "missing" and len(rows(db, "prediction")) == 1


def test_anonymous():
    def exchange(req):
        assert (
            req.method == "GET"
            and req.url.host == "openapi.okx.com"
            and not any(x.startswith("ok-access") for x in req.headers)
        )
        return httpx.Response(200, json={"code": "0", "data": []})

    with httpx.Client(transport=httpx.MockTransport(exchange)) as c:
        assert public(c, "public/time")[0] == []
        with pytest.raises(ValueError):
            public(c, "account/balance")
        with pytest.raises(ValueError):
            public(c, "trade/order")


def test_cannot_backdate_clock_or_overflow(tmp_path):
    q = Recorder(tmp_path, {})
    assert q.clock_failure(T) == "clock"
    q.clock_value = {"offsetMs": -450, "sampledAtMs": T, "uncertaintyMs": 550}
    assert q.clock_failure(T - 1) == "clock" and q.clock_failure(T) is None
    assert q.clock_failure(T + 120001) == "clock"
    q.clock_value["uncertaintyMs"] += 1
    assert q.clock_failure(T) == "clock"
    for _ in range(q.q.maxsize + 1):
        q.enqueue("event", {"kind": "account", "positions": []}, T)
    assert q.dropped == 1 and q.q.full()
    with closing(database(tmp_path, True)) as db:
        tape = Tape(db, q.books, {}, clock=lambda: T)
        with pytest.raises(ValueError), db:
            tape.health("discarded")
            raise ValueError
        assert not rows(db, "health")
        tape.grid(BTC, T, failed=q.clock_failure(T))
        assert rows(db, "sample")[0]["reason"] == "clock"
        assert not rows(db, "prediction")


def test_entry_mid_and_liquidity(tmp_path):
    q = Recorder(tmp_path, {})
    q.enqueue("entry_top", BTC, "fixture-client", D("99.99"), D("100.01"), str(T))
    q.enqueue("liquidity", BTC, "fixture-id", "M")
    q.events(
        [
            {
                "kind": "fill",
                "side": "sell",
                "instId": BTC,
                "clOrdId": "fixture-client",
                "tradeId": "fixture-id",
                "fillPx": "99.98",
                "slippageBps": "1",
                "fee": "-0.01",
                "feeCcy": "USDT",
            }
        ],
        T + 3,
    )
    with closing(database(tmp_path, True)) as db:
        tape = Tape(db, q.books, {}, clock=lambda: T + 4)
        bridge = Bridge(tape)
        with db:
            while not q.q.empty():
                q.consume(tape, bridge, q.q.get())
        item = rows(db, "execution")[0]
        assert (
            item["liquidity"] == "maker"
            and item["midSlippageBps"] == 2
            and item["slippageBps"] == 1
        )
        assert item["decisionMidTsMs"] == T and item["decisionMidPx"] == "100.00"
        assert not rows(db, "decision") and "fixture-" not in str(item)
