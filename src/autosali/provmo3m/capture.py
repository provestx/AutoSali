"""有界单向队列和独立匿名采集器。与模拟账户客户端、网络连接和日志隔离。"""

import asyncio
import json
import shutil
import sqlite3
from contextlib import closing
from queue import Empty, Full, Queue
from threading import Event, Thread

import httpx
from websockets.exceptions import WebSocketException

from .. import demo_three as three
from ..okx.wire import ORIGIN, number, timestamp
from ..okx.ws import DirectConnection
from ..updates import simulation, unified
from . import MINUTE, NS, PRODUCTS, PUBLIC, SWAPS, clocks, now
from .bridge import Bridge, select
from .evidence import Books, uid
from .schedule import Schedule, clock_valid
from .tape import Tape, database

URL = "wss://ws.okx.com/ws/v5/public"
READ_ERRORS = (
    ValueError,
    KeyError,
    IndexError,
    TypeError,
    OSError,
    ArithmeticError,
    httpx.HTTPError,
    WebSocketException,
)
GET = ("public/instruments", "market/history-candles", "public/time")


def public(client, path, **params):
    if path not in GET or params.get("instId") not in (*PRODUCTS, None):
        raise ValueError
    req = httpx.Request("GET", ORIGIN + "/api/v5/" + path, params=params)
    reply = client.send(req, auth=None, follow_redirects=False)
    recv = clocks()
    if reply.status_code != 200 or reply.headers.get("x-simulated-trading", "0") != "0":
        raise ValueError
    obj = reply.json()
    if obj["code"] != "0" or not isinstance(obj["data"], list):
        raise ValueError
    return obj["data"], recv


def specs(rows):
    for item in rows:
        s = item["instId"]
        if s not in PRODUCTS:
            continue
        if item["instType"] != ("SWAP" if s in SWAPS else "SPOT") or item["state"] != "live":
            continue
        if s in SWAPS and (
            item["ctValCcy"] != s.split("-")[0]
            or item["settleCcy"] != "USDT"
            or item["ctType"] != "linear"
        ):
            continue
        for k in ("tickSz", "lotSz", *(("ctVal",) if s in SWAPS else ())):
            number(item[k], positive=True)
        yield (
            s,
            {
                "tickSize": item["tickSz"],
                "lotSize": item["lotSz"],
                "ctVal": item.get("ctVal") or None,
                "ctValCcy": item.get("ctValCcy") or None,
            }
            if s in SWAPS
            else {
                "tickSize": item["tickSz"],
                "lotSize": item["lotSz"],
                "ctVal": None,
                "ctValCcy": None,
            },
        )


class Recorder:
    def __init__(self, home, model, mode="shadow", *, observation=None):
        self.observation = observation
        self.home, self.model, self.mode = home, model, mode
        self.done = Event()
        self.q = Queue(1024)
        self.books = Books()
        self.dropped = 0
        self.writes = 0
        self.issue = None
        self.last_ready = {}
        self.clock_value = {}
        self.worker = Thread(target=self.run, daemon=True, name="provmo-tape")

    def enqueue(self, *item):
        try:
            self.q.put_nowait(item)
        except Full:
            self.dropped += 1

    def events(self, events, at):
        try:
            for r in events:
                self.enqueue("event", select(r), at)
        except (ValueError, KeyError, TypeError):
            self.dropped += 1

    def close(self):
        self.done.set()

    async def stream(self):
        delay = 1
        while not self.done.is_set():
            conn = uid()
            try:
                async with DirectConnection(
                    URL, proxy=None, open_timeout=5, close_timeout=1, max_size=65536, max_queue=64
                ) as ws:
                    await ws.send(
                        json.dumps(
                            {
                                "op": "subscribe",
                                "args": [{"channel": "books5", "instId": s} for s in PRODUCTS],
                            }
                        )
                    )
                    self.enqueue("health", "connected", {"connectionId": conn})
                    while not self.done.is_set():
                        data = await asyncio.wait_for(ws.recv(), 10)
                        recv = clocks()
                        msg = json.loads(data)
                        if msg.get("event") == "subscribe":
                            continue
                        if (
                            "event" in msg
                            or msg["arg"]["channel"] != "books5"
                            or len(msg["data"]) != 1
                        ):
                            raise ValueError
                        s = msg["arg"]["instId"]
                        if self.books.add(s, msg["data"][0], conn, recv):
                            self.enqueue(
                                "health", "sequence_break", {"connectionId": conn, "symbol": s}
                            )
                        delay = 1
            except READ_ERRORS:
                self.books.reset(PRODUCTS)
                self.enqueue("health", "disconnect", {"connectionId": conn, "retrySec": delay})
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)

    def rest(self):
        with httpx.Client(trust_env=False, timeout=3) as client:
            first = True
            refresh = 0
            while not self.done.is_set():
                if now() >= refresh:
                    refresh = now() + 3600000
                    for kind in ("SPOT", "SWAP"):
                        try:
                            rows, recv = public(client, GET[0], instType=kind)
                            for s, x in specs(rows):
                                self.enqueue("spec", s, x, recv)
                        except READ_ERRORS:
                            refresh = now() + MINUTE
                            self.enqueue("health", "instrument_unavailable", {"productType": kind})
                try:
                    before = clocks()
                    rows, recv = public(client, GET[2])
                    remote = timestamp(rows[0]["ts"])
                    self.enqueue(
                        "clock",
                        {
                            "offsetMs": remote - (recv[0] + before[0]) // (2 * NS),
                            "uncertaintyMs": (recv[1] - before[1]) // (2 * NS) + 1,
                            "sampledAtMs": recv[0] // NS,
                        },
                    )
                except READ_ERRORS:
                    self.enqueue("clock", {})
                for s in SWAPS:
                    if self.done.is_set():
                        return
                    try:
                        rows, recv = public(client, GET[1], instId=s, bar="1m", limit="65")
                        if not rows:
                            raise ValueError
                        self.enqueue("bars", s, rows, recv, uid())
                    except READ_ERRORS:
                        self.enqueue("health", "bars_unavailable", {"symbol": s})
                if first:
                    self.enqueue("startup")
                    first = False
                self.done.wait((MINUTE - now() % MINUTE + 3000) / 1000)

    def pulse(self, tape, code, **more):
        with self.books.lock:
            samples = sorted(self.books.latencies)
            self.books.latencies.clear()
            for s, q in self.books.history.items():
                if q:
                    self.last_ready[s] = q[-1]["readyUtcNs"]

        def pct(p):
            return str(samples[int((len(samples) - 1) * p)]) if samples else None

        tape.health(
            code,
            clockSource="system_utc+monotonic/okx_public_time",
            offsetMs=self.clock_value.get("offsetMs"),
            uncertaintyMs=self.clock_value.get("uncertaintyMs"),
            clockSampleMs=self.clock_value.get("sampledAtMs"),
            latestReadyUtcNs=self.last_ready.copy(),
            processP50Ns=pct(0.5),
            processP95Ns=pct(0.95),
            processP99Ns=pct(0.99),
            dropped=self.dropped,
            writeFailures=self.writes,
            queueDepth=self.q.qsize(),
            duplicates=self.books.duplicates,
            late=self.books.late,
            diskFreeBytes=shutil.disk_usage(self.home).free,
            **more,
        )

    def clock_failure(self, at):
        return None if clock_valid(self.clock_value, at) else "clock"

    def consume(self, tape, bridge, item):
        op, *args = item
        if op == "capture":
            bridge.capture(*args)
        elif op in ("entry_top", "liquidity"):
            bridge.feedback(op, *args)
        elif op == "event":
            bridge.event(*args)
        elif op == "health":
            tape.health(args[0], **args[1])
        elif op == "spec":
            symbol, fields, recv = args
            tape.put("instrument", symbol, **fields, recvUtcNs=str(recv[0]))
        elif op == "bars":
            sym, rows, recv, conn = args
            valid = tape.bars(sym, PUBLIC, rows, recv, None, conn)
            if valid:
                self.last_ready[sym + "/1m"] = valid[-1]["readyUtcNs"]
        elif op == "clock":
            self.clock_value = args[0]
            if self.clock_value:
                self.clock_value["readyUtcNs"] = str(clocks()[0])
            else:
                tape.health("clock_unavailable")
        elif op == "startup":
            if self.observation:
                return
            at = now()
            for s in SWAPS:
                tape.grid(s, at, trigger="startup", failed=self.clock_failure(at))
        else:
            raise ValueError

    def collect(self, db):
        tape = Tape(db, self.books, self.model, mode=self.mode)
        with db:
            try:
                from autosali.updates import model_library

                tape.component = self.observation or model_library.active(self.home)
                if tape.component:
                    from .observation import bind

                    bind(tape)
                task = None if tape.component else simulation.active(self.home)
                if task is not None:
                    if task["models"]["A"] != self.model:
                        raise ValueError
                    tape.shadow = task
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                tape.health("simulation_package_rejected")
        bridge = Bridge(tape)
        last = db.execute("SELECT max(at) FROM event").fetchone()[0]
        with db:
            self.pulse(
                tape,
                "start",
                previousWrittenAtMs=last,
                unobservedFromMs=last,
                runMode=self.mode,
                packageSha256=self.observation.digest
                if self.observation
                else (
                    unified.PACKAGE if unified.state(self.home) == unified.PACKAGE else three.PIN
                ),
            )
        wall, mono = clocks()
        if self.observation:
            from .observation import ObservationSchedule

            schedule = ObservationSchedule(wall // NS, standalone=True)
        else:
            schedule = Schedule(wall // NS)
        tick = (wall // (1000 * NS) + 1) * 1000
        next_pulse = tick + MINUTE
        Thread(target=lambda: asyncio.run(self.stream()), daemon=True, name="provmo-books").start()
        Thread(target=self.rest, daemon=True, name="provmo-bars").start()
        while not self.done.is_set() or not self.q.empty():
            stamp, m = clocks()
            at = stamp // NS
            jump = abs((stamp - wall) - (m - mono)) > 100 * NS
            try:
                with tape.batch():
                    if jump or at - tick > 1500:
                        self.books.reset(PRODUCTS)
                        tape.health("clock_jump" if jump else "scheduler_gap", fromMs=tick, toMs=at)
                        if jump:
                            self.clock_value = {}
                            wall, mono = stamp, m
                        tick = max(tick, at // 1000 * 1000 + 1000)
                    if at >= next_pulse:
                        self.pulse(tape, "heartbeat")
                        next_pulse = at + MINUTE
                        if shutil.disk_usage(self.home).free < 256 * 1024 * 1024:
                            tape.health("disk_pressure")
                            self.issue = "disk_pressure"
                            self.done.set()
                    if at >= tick:
                        tape.quotes(tick)
                        tape.settle()
                        tick += 1000
                    for _ in range(64):
                        try:
                            item = self.q.get_nowait()
                        except Empty:
                            break
                        try:
                            db.execute("SAVEPOINT projection")
                            self.consume(tape, bridge, item)
                            db.execute("RELEASE projection")
                        except (KeyError, IndexError, ArithmeticError, TypeError, ValueError):
                            db.execute("ROLLBACK TO projection")
                            db.execute("RELEASE projection")
                            self.dropped += 1
                            tape.health("invalid_" + item[0])
                if not self.done.is_set():
                    schedule.issue(tape, self, at)
                if self.q.empty():
                    self.done.wait(0.05)
            except (sqlite3.Error, OSError):
                self.writes += 1
                self.issue = "write_failure"
                if self.writes >= 3:
                    break
                self.done.wait(0.5)
        with db:
            tape.settle()
            self.pulse(tape, "stop", unpairedInputs=len(bridge.inputs))

    def run(self):
        try:
            from ..local import exclusive

            with closing(database(self.home, True)) as db, exclusive(self.home, "provmo-3m.lock"):
                self.collect(db)
        except Exception:  # noqa: BLE001 -- 线程异常只记分类，禁止记录外部数据。
            self.issue = "recorder_unavailable"
        finally:
            self.done.set()


def start(home, model, *, observation=None):
    try:
        recorder = Recorder(
            home, model, "observation" if observation else "shadow", observation=observation
        )
        recorder.worker.start()
        return recorder
    except (RuntimeError, OSError):
        return None
