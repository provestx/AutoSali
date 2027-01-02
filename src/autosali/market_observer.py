"""官方模拟盘的单向行情旁路。只接收已冻结的公开输入，不执行模型或策略。"""

import os
import shutil
import time
import zlib
from queue import Empty, Full, Queue
from tempfile import NamedTemporaryFile
from threading import Event, Thread
from uuid import uuid4

import msgspec

from . import passive_bridge as bridge
from .flow_market_feed import MINUTE, PLAN, STEP
from .flow_market_tape import folder
from .updates.payload import require, sha


def _encode(target, inputs):
    if inputs is None:
        return None
    cache, specs, data, proof, ranks = inputs
    # Book.prepare 每格另建字典，已确认的 PublicMinute 不可变。
    # 只保存刚过去的一格。缺口不从下一格的预热历史回填。
    end = target - MINUTE
    stamps = range(end - STEP, end, MINUTE)
    bars = {name: [history[k] for k in stamps if k in history] for name, history in cache.items()}
    return {
        "schema": "confirmed-minute-v1",
        "plan": PLAN.digest,
        "step_ms": STEP,
        "specs": specs,
        "proof": proof,
        "ranked": ranks,
        "bars": bars,
        **data,
    }


def _save(root, run, target, inputs, losses, base, previous):
    path = folder(folder(root / "observer-v1") / run)
    out = folder(path / "bridge")
    baseline = None
    failure = "not_recorded"
    if inputs and base:
        try:
            baseline = bridge.forecast(target, base, inputs)
            bridge.publish(out, target, baseline)
            failure = None
        except Exception:  # noqa: BLE001
            baseline = None
            failure = "invalid_or_unwritable"
    market = _encode(target, inputs)
    if market:
        bridge.minutes(out, market["bars"], market["restored"])
    raw = msgspec.json.encode(market)
    payload = msgspec.json.encode(
        {
            "schema": "capture-v1",
            "run": run,
            "target_ms": target,
            "losses": losses,
            "previous_saved_ms": previous,
            "baseline_issue": failure,
            "baseline_sha256": sha(bridge.wire(baseline)) if baseline else None,
            "market_sha256": sha(raw) if market else None,
            "market": msgspec.Raw(raw),
            "prediction": None,
            "reason": "no_adapter" if market else "missing_packet",
            "encoded_local_ms": time.time_ns() // 1_000_000,
        }
    )
    with NamedTemporaryFile(dir=path) as temp:
        temp.write(zlib.compress(payload, 1))
        temp.flush()
        os.fsync(temp.fileno())
        os.link(temp.name, path / f"{target}.json.zlib")
    return failure == "invalid_or_unwritable"


class Observer:
    def __init__(self, root, clock_view=None):
        self.next_check = 0
        self.clock_view = clock_view
        self.clock_valid = False
        self.run = str(uuid4())
        self.root = root
        self.queue = Queue(maxsize=2)
        self.closed = Event()
        self.enabled = True
        self.samples = self.missing = self.errors = self.dropped = 0
        self.last = None
        self.paused = False
        self.writing = False
        self.worker = Thread(target=self._write, daemon=True, name="public-observer")
        self.worker.start()

    def set_enabled(self, enabled):
        self.enabled = enabled
        if not enabled:
            self.clock_valid = False
            while True:
                try:
                    self.queue.get_nowait()
                except Empty:
                    break
                self.dropped += 1
                self.queue.task_done()

    def close(self):
        self.closed.set()
        self.set_enabled(False)

    def _space(self):
        root = folder(self.root / "observer-v1")
        require(shutil.disk_usage(root).free > 2 * 1024**3, "采集磁盘空间不足")
        if time.monotonic() >= self.next_check:
            used = sum(p.lstat().st_size for p in root.rglob("*"))
            require(used < 4 * 1024**3, "采集目录已满")
            self.next_check = time.monotonic() + 1800
        return folder(root / self.run)

    def status(self):
        return {
            "run": self.run,
            "mode": "capture",
            "clock": self.clock_valid,
            "enabled": self.enabled,
            "samples": self.samples,
            "missing": self.missing,
            "errors": self.errors,
            "dropped": self.dropped,
            "pending": self.queue.qsize() + int(self.writing),
        }

    def offer(self, target, book=None, data=None, proof=None, ranks=None, base=None):
        if self.closed.is_set() or (self.last is not None and target <= self.last):
            return
        previous, self.last = self.last, target
        if not self.enabled:
            self.paused = True
            return
        skipped = 0 if previous is None or self.paused else (target - previous) // STEP - 1
        self.paused = False
        self.missing += max(0, skipped) + int(data is None)
        try:
            inputs = None
            if data is not None:
                fields = (
                    "expected_ids",
                    "open_ms",
                    "received_ms",
                    "ready_ms",
                    "uncertainty_ms",
                    "funding",
                    "calendars",
                    "prior_unavailable",
                )
                public = {k: data[k] for k in fields}
                public["restored"] = book.restored
                inputs = book.cache, book.specs, public, proof, ranks
            self.queue.put_nowait((target, inputs, self.missing, self.dropped, base))
        except Full:
            self.dropped += 1
        except Exception:  # noqa: BLE001
            self.errors += 1

    def _write(self):
        previous = None
        next_clock = 0
        while not self.closed.is_set() or not self.queue.empty():
            if self.enabled and self.clock_view and time.monotonic() >= next_clock:
                try:
                    path = self._space()
                    bridge.project(folder(path / "bridge"), self.clock_view[0])
                    self.clock_valid = True
                except Exception:  # noqa: BLE001
                    self.clock_valid = False
                next_clock = time.monotonic() + 15
            try:
                target, inputs, missing, dropped, base = self.queue.get(timeout=0.25)
            except Empty:
                continue
            self.writing = True
            try:
                losses = {"missing": missing, "dropped": dropped, "errors": self.errors}
                if not self.enabled:
                    self.dropped += 1
                    continue
                self._space()
                self.errors += int(
                    _save(self.root, self.run, target, inputs, losses, base, previous)
                )
                previous = target
                self.samples += int(inputs is not None)
            except Exception:  # noqa: BLE001
                self.errors += 1
            finally:
                del inputs, base
                self.writing = False
                self.queue.task_done()


def dispatch(control, req, window):
    require(
        control.managed
        and control.window
        and window
        and not control.stopping
        and control.demo is not None
        and control.account is None,
        "仅限本机官方模拟管理窗口",
    )
    run = getattr(control.demo.session, "_fifteen", None)
    observer = getattr(getattr(run, "market", None), "observer", None)
    require(observer is not None and not observer.closed.is_set(), "当前没有采集会话")
    if set(req) != {"op"}:
        require(
            set(req) == {"op", "run", "enabled"}
            and req["run"] == observer.run
            and type(req["enabled"]) is bool,
            "请刷新采集状态",
        )
        observer.set_enabled(req["enabled"])
    return {"observer": observer.status()}
