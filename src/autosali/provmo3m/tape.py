"""单写入方，用 SQLite WAL 保存原子事件和待办。导出只读一致快照。"""

import hashlib
import json
import math
import os
import sqlite3
import stat
import time
from collections import deque
from contextlib import contextmanager
from decimal import Decimal as D

from .. import demo_three as three
from . import (
    MINUTE,
    NS,
    PUBLIC,
    ROOT,
    SCHEMA,
    STEP,
    SWAPS,
    digest,
    encode,
    missing,
    now,
    observation,
)
from .evidence import bar, basis, mid, outcome, pair, uid
from .schedule import CONTRACT, INELIGIBLE, LAGGED, LEAD, NATIVE, candidate, window

FIELDS = (
    "inputSpec",
    "inputStartMs",
    "inputEndExclusiveMs",
    "barIds",
    "inputCloses",
    "inputVolumes",
    "volumeUnit",
    "featureVersion",
    "basisRef",
)
FEATURE = "ProvMO-0.1.0/3m/r1,3,10,30;rms10,30;range30;volume3:30/z6/binary64"
GRID = "grid_close_180"
GENERATED = "generated_mid_180"
STREAM = {
    "scan": "events",
    "quote": "market",
    "bar1m": "market",
    "instrument": "market",
    "label": "labels",
    "health": "health",
    "execution": "demo",
    "position": "demo",
    "plan": "events",
    "candidate_input": "events",
    "seal": "events",
    "sample": "events",
    "prediction": "events",
    "decision": "events",
    "pair": "events",
}


def database(home, write=False):
    root = home / ROOT
    if write:
        root.mkdir(mode=0o700, exist_ok=True)
    for path in (home, root):
        s = path.lstat()
        if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
            raise ValueError("请核对研究目录权限")
    path = root / "journal.sqlite"
    if write:
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(fd)
    s = path.lstat()
    if (
        not stat.S_ISREG(s.st_mode)
        or s.st_uid != os.getuid()
        or s.st_mode & 0o077
        or s.st_nlink != 1
    ):
        raise ValueError
    db = sqlite3.connect(path.as_uri() + ("?mode=rw" if write else "?mode=ro"), uri=True, timeout=2)
    db.execute("PRAGMA trusted_schema=OFF")
    if not write:
        return db
    db.executescript("""
    PRAGMA journal_mode=WAL;
    PRAGMA synchronous=FULL;
    CREATE TABLE IF NOT EXISTS event(id TEXT PRIMARY KEY,at INTEGER,stream TEXT,kind TEXT,symbol TEXT,src TEXT,k INTEGER,ref TEXT,body BLOB,sha TEXT);
    CREATE INDEX IF NOT EXISTS by_time ON event(at);
    CREATE INDEX IF NOT EXISTS by_key ON event(kind,symbol,src,k);
    CREATE INDEX IF NOT EXISTS by_ref ON event(ref,kind);
    CREATE TABLE IF NOT EXISTS todo(sample TEXT,spec TEXT,due INTEGER,body BLOB,status TEXT,PRIMARY KEY(sample,spec));
    CREATE INDEX IF NOT EXISTS by_due ON todo(status,due);
    CREATE INDEX IF NOT EXISTS by_revision ON todo(spec,due);
    CREATE INDEX IF NOT EXISTS by_stream_time ON event(stream,at);
    CREATE TABLE IF NOT EXISTS export_revision(day TEXT PRIMARY KEY,revision INTEGER);
    CREATE TABLE IF NOT EXISTS local_alias(key TEXT PRIMARY KEY,alias TEXT);
    """)
    observation.prepare(db)
    return db


def checked(body, sha):
    if hashlib.sha256(body).hexdigest() != sha:
        raise ValueError("研究日志摘要冲突")
    return json.loads(body)


class Tape:
    def __init__(
        self,
        db,
        books,
        model,
        *,
        clock=now,
        monotonic=time.monotonic_ns,
        source=PUBLIC,
        mode="shadow",
    ):
        self.db, self.books, self.model, self.clock = db, books, model, clock
        self.monotonic = monotonic
        self.sid, self.seq = uid(), 0
        self.source, self.mode = source, mode
        self.history = {s: deque(maxlen=181) for s in SWAPS}
        self.last_grid = None
        self.spreads = {}
        self.issuing = None
        self.comparisons = []
        self.component = None
        self.shadow = None
        self.shadow_state = None

    @contextmanager
    def batch(self):
        """FULL 同步提交成功才可追加回执。崩溃留下的无回执预测永不补签。"""
        if self.db.in_transaction or self.issuing is not None:
            raise RuntimeError("封存必须使用独立事务")
        self.issuing = []
        try:
            with self.db:
                yield
            if not self.issuing and not self.comparisons:
                return
            confirmed = self.clock()
            mono = self.monotonic()
            with self.db:
                for pred in self.issuing:
                    # 单个投影可能已由外层 SAVEPOINT 回滚。
                    if not self.db.execute(
                        "SELECT 1 FROM event WHERE id=?", (pred["eventId"],)
                    ).fetchone():
                        continue
                    if result := pred.get("shadow02"):
                        # 与已提交的预测一起前进。未提交、已回滚或新会话不沿用此状态。
                        self.shadow_state = (pred["scheduledAtMs"], result["balanceAfter"])
                    generated_mono = pred["generatedMonoNs"]
                    drift = (
                        (confirmed - pred["generatedAtMs"]) * NS - (mono - int(generated_mono))
                        if generated_mono
                        else 0
                    )
                    self.put(
                        "seal",
                        pred["instId"],
                        pred["marketSource"],
                        sampleId=pred["sampleId"],
                        predictionId=pred["predictionId"],
                        predictionSha256=hashlib.sha256(encode(pred)).hexdigest(),
                        scheduledAtMs=pred["scheduledAtMs"],
                        cutoffMs=pred["cutoffMs"],
                        generatedAtMs=pred["generatedAtMs"],
                        predictionWrittenAtMs=pred["writtenAtMs"],
                        confirmedAtMs=confirmed,
                        sealedAtMs=confirmed,
                        confirmedMonoNs=str(mono),
                        clockReversed=confirmed < pred["writtenAtMs"] or abs(drift) > 100 * NS,
                        **INELIGIBLE,
                    )
                for row, generated_mono in self.comparisons:
                    observation.seal(self, row, generated_mono, confirmed, mono)
        finally:
            self.comparisons.clear()
            self.issuing = None

    def put(self, kind, sym=None, src=None, *, key=None, **data):
        self.seq += 1
        row = missing(
            dict(
                schemaVersion=SCHEMA,
                type=kind,
                eventId=uid(),
                sessionId=self.sid,
                writtenAtMs=self.clock(),
                seq=self.seq,
                venue="OKX",
                instId=sym,
                marketSource=src or self.source,
                **data,
            )
        )
        body = encode(row)
        self.db.execute(
            "INSERT INTO event VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                row["eventId"],
                row["writtenAtMs"],
                STREAM[kind],
                kind,
                sym,
                row["marketSource"],
                key,
                data.get("sampleId"),
                body,
                hashlib.sha256(body).hexdigest(),
            ),
        )
        return row

    def health(self, code, **data):
        self.put("health", status=code, **data)

    def last(self, kind, sym, src, key):
        row = self.db.execute(
            "SELECT body,sha FROM event WHERE kind=? AND symbol=? AND src=? AND k=? ORDER BY rowid DESC LIMIT 1",
            (kind, sym, src, key),
        ).fetchone()
        return checked(*row) if row else None

    def public_bar(self, sym, src, k, cutoff, *, current=False):
        for r in self.db.execute(
            "SELECT body,sha FROM event WHERE kind='bar1m' AND symbol=? AND src=? AND k=? ORDER BY rowid DESC",
            (sym, src, k),
        ):
            b = checked(*r)
            if (
                b["channel"] == "history-candles"
                and b["confirm"]
                and (not current or b["sessionId"] == self.sid)
                and (cutoff is None or int(b["readyUtcNs"]) <= cutoff * NS)
            ):
                return b
        return None

    def bars(self, sym, src, raw, recv, ready, conn, channel="history-candles"):
        out = []
        for r in sorted(raw, key=lambda x: int(x[0])):
            if len(r) == 9 and r[8] == "0":
                continue
            b = bar(r, recv, ready, conn, channel)
            if (
                int(b["recvUtcNs"]) < b["endExclusiveMs"] * NS
                or int(b["recvUtcNs"]) > int(b["readyUtcNs"])
                or int(b["recvMonoNs"]) > int(b["readyMonoNs"])
            ):
                raise ValueError("分钟线时钟异常")
            k = b["openMs"]
            old = self.last("bar1m", sym, src, k)
            if channel == "history-candles" and old and old["channel"] != channel:
                old = self.public_bar(sym, src, k, None)
            elif old and old["channel"] != channel:
                old = None
            if (
                old
                and old["sessionId"] == self.sid
                and int(old["readyUtcNs"]) <= int(b["readyUtcNs"])
                and all(b[x] == old[x] for x in ("open", "high", "low", "close", "volume"))
            ):
                out.append(old)
                continue
            b.update(
                firstConfirmedReadyUtcNs=old["firstConfirmedReadyUtcNs"]
                if old
                else b["readyUtcNs"],
                revision=old["revision"] + 1 if old else 1,
                supersedes=old["barId"] if old else None,
            )
            out.append(self.put("bar1m", sym, src, key=k, **b))
            # 只触发受修订边界影响的标签，不重算历史预测。
            if channel == "history-candles" and (
                not old or old["close"] != b["close"] or old["volume"] != b["volume"]
            ):
                if src == self.source:
                    observation.settle(self, changed=(sym, k + MINUTE))
                for (payload,) in self.db.execute(
                    "SELECT body FROM todo WHERE spec=? AND due IN (?,?)",
                    (GRID, k + MINUTE, k + MINUTE + STEP),
                ).fetchall():
                    item = json.loads(payload)
                    if item["instId"] == sym and item["marketSource"] == src:
                        self.resolve(item)
        return out

    def quotes(self, g):
        if self.last_grid is not None and g != self.last_grid + 1000:
            for values in self.history.values():
                values.clear()
            self.health("grid_gap", fromMs=self.last_grid + 1000, toMs=g)
        self.last_grid = g
        for sym in SWAPS:
            quotes = [
                self.put("quote", leg, key=g, **self.books.at(leg, g)) for leg in (sym, sym[:-5])
            ]
            self.history[sym].append(pair(*quotes))
            q = quotes[0]
            self.spreads[sym] = (
                float((D(q["askPx"]) - D(q["bidPx"])) * 10000 / mid(q))
                if q["snapshotValid"]
                else None
            )

    def basis_at(self, sym, t, src):
        if src != self.source or sym not in SWAPS or self.last_grid != t:
            return None, {
                "validHistoryN": None,
                "currentValid": None,
                "basisBps": None,
                "basisMeanBps": None,
                "basisStdBps": None,
                "basisZ": None,
                "fallback": True,
                "fallbackReason": "not_aligned",
            }
        ref = {
            "sessionId": self.sid,
            "instId": sym,
            "firstGridMs": t - STEP,
            "lastGridMs": t,
            "version": "books5.v1",
        }
        h = self.history[sym]
        return ref, basis(
            [None] * (181 - len(h)) + list(h), len(h) < 181 or self.books.interrupted(sym, t)
        )

    def grid(self, sym, t, *, trigger="grid", failed=None, clock_info=None):
        planned = trigger == "grid"
        if sym not in SWAPS or trigger not in ("grid", "startup") or (planned and t % STEP):
            raise ValueError
        if planned and (
            self.last("plan", sym, self.source, t) or self.last("sample", sym, self.source, t)
        ):
            return
        cutoff = t - LEAD if planned else t
        end = t // MINUTE * MINUTE - MINUTE
        sample_id = uid()
        bars, pred, generated, generated_mono = [], None, None, None
        if not failed:
            bars, failed = window(self, sym, end, 31, cutoff)
        if not failed:
            try:
                if self.model is None:
                    failed = "model_unavailable"
                else:
                    pred = three.score(
                        self.model, end, [b["close"] for b in bars], [b["volume"] for b in bars]
                    )
                    generated = self.clock()
                    generated_mono = self.monotonic()
            except (ValueError, ArithmeticError, KeyError, TypeError, IndexError):
                failed = "invalid_input"
        if planned:
            if not failed and not self.valid_prediction(pred, generated):
                failed, pred, generated = "invalid_input", None, None
            self.put(
                "plan",
                sym,
                key=t,
                sampleId=sample_id,
                scheduledAtMs=t,
                cutoffMs=cutoff,
                trigger=trigger,
                clockContract=CONTRACT,
                inputVersion=LAGGED,
                modelId="A",
                modelVersion="0.1.0",
                weightsSha256=three.WEIGHTS,
                clock=clock_info,
                reason=failed,
                **INELIGIBLE,
            )
        shadow = None
        if planned and sym == SWAPS[0]:
            shadow = candidate(
                self,
                sample_id,
                t,
                cutoff,
                end,
                failed if failed in ("clock", "started_after_cutoff", "scheduler_gap") else None,
                bars,
                pred if not failed else None,
            )
        result = self.sample(
            sym,
            self.source,
            t,
            cutoff,
            end,
            bars,
            pred,
            generated,
            trigger,
            failed,
            sample_id=sample_id,
            generated_mono=generated_mono,
            shadow=shadow,
        )
        # 研究旁路独立记录，不把新输出混入旧版预测、资格或策略的输入。
        if (
            planned
            and self.component
            and self.component.observation == 180
            and not failed
            and self.issuing is not None
        ):
            self.compare_component(sym, t, cutoff, end, sample_id, bars)
        return result

    def compare_component(self, sym, t, cutoff, end, sample_id, bars):
        try:
            self._compare_component(sym, t, cutoff, end, sample_id, bars)
        except (ValueError, ArithmeticError, TypeError, KeyError):
            self.health("component_inference_rejected")

    def _compare_component(self, sym, t, cutoff, end, sample_id, bars):
        horizon = self.component.observation
        head = self.component.head(horizon)[0]
        if head.needs_eth and sym != SWAPS[0]:
            return  # 参考币不作为自身预测对象
        if head.lookback > len(bars):
            bars, reason = window(self, sym, end, head.lookback, cutoff)
            if reason:
                self.health("component_input_gap", symbol=sym, sampleId=sample_id, reason=reason)
                return
        eth = []
        if head.needs_eth:
            eth, reason = window(self, SWAPS[1], end, 31, cutoff)
            if reason:
                self.health(
                    "component_input_gap", symbol=SWAPS[1], sampleId=sample_id, reason=reason
                )
                return
        observation.bind(self)
        comparison = self.component.score(
            horizon,
            [b["close"] for b in bars],
            [b["volume"] for b in bars],
            eth_closes=[b["close"] for b in eth],
        )
        issued = self.clock()
        if cutoff <= issued < t:
            generated_mono = self.monotonic()
            record = self.put(
                "health",
                status="component_shadow",
                component=comparison,
                horizonSeconds=horizon,
                inputEndExclusiveMs=end,
                lastInputReadyUtcNs=str(max(int(b["readyUtcNs"]) for b in [*bars, *eth])),
                symbol=sym,
                sampleId=sample_id,
                scheduledAtMs=t,
                cutoffMs=cutoff,
                generatedAtMs=issued,
                barIds=[b["barId"] for b in bars],
                ethBarIds=[b["barId"] for b in eth],
            )
            self.comparisons.append((record, generated_mono))
        else:
            self.health("component_late", symbol=sym, sampleId=sample_id)

    @staticmethod
    def valid_prediction(pred, generated):
        return (
            isinstance(pred, (tuple, list))
            and len(pred) == 2
            and all(type(x) in (int, float) for x in pred)
            and 0 <= pred[0] <= 1
            and math.isfinite(pred[1])
            and isinstance(generated, int)
        )

    def sample(
        self,
        sym,
        src,
        t,
        cutoff,
        end,
        bars,
        pred,
        generated,
        trigger,
        failed=None,
        *,
        native=False,
        decision=None,
        paired=None,
        sample_id=None,
        generated_mono=None,
        shadow=None,
    ):
        if pred is not None and not self.valid_prediction(pred, generated):
            failed, pred, generated = "invalid_input", None, None
        spec = "native" if native else "lag1_31"
        ref, stats = self.basis_at(sym, cutoff, src) if not native else self.basis_at(sym, -1, src)
        complete = len(bars) == 31 and all(
            b["openMs"] == end - (31 - i) * MINUTE
            and int(b["readyUtcNs"]) <= ((decision or {}).get("ready") or cutoff * NS)
            for i, b in enumerate(bars)
        )
        if not complete and not failed:
            raise ValueError("输入证据不全")
        inputs = {
            "inputSpec": spec,
            "inputStartMs": end - 31 * MINUTE,
            "inputEndExclusiveMs": end,
            "barIds": [b["barId"] for b in bars] if complete else None,
            "inputCloses": [b["close"] for b in bars] if complete else None,
            "inputVolumes": [b["volume"] for b in bars] if complete else None,
            "volumeUnit": "contracts",
            "featureVersion": FEATURE,
            "basisRef": ref,
        }
        sample = sample_id or uid()
        version = NATIVE if native else LAGGED
        latest_ready = max((int(b["readyUtcNs"]) for b in bars), default=None)
        hashed = digest(inputs) if complete else None
        reason = failed or ("no_signal" if decision and decision.get("side") == "flat" else None)
        row = self.put(
            "sample",
            sym,
            src,
            key=t if not native and trigger == "grid" else None,
            sampleId=sample,
            trigger=trigger,
            clockContract=CONTRACT if not native else None,
            inputVersion=version,
            lastInputReadyUtcNs=str(latest_ready) if latest_ready is not None else None,
            runMode="demo" if native and src != "replay" else self.mode,
            domain=sym.split("-")[0] if sym in SWAPS else "other",
            horizonSec=180,
            inputSpreadBps=decision.get("spread")
            if decision
            else self.spreads.get(sym)
            if self.last_grid == cutoff
            else None,
            scheduledAtMs=t,
            nativeScheduledAtMs=decision.get("scheduled") if decision else None,
            cutoffUtcNs=str(decision["ready"])
            if decision and decision.get("ready")
            else str(cutoff * NS),
            cutoffMs=cutoff,
            generatedAtMs=generated,
            decisionAtMs=decision.get("at") if decision else None,
            status="ok"
            if pred
            else "failed"
            if failed
            in ("clock", "timeout", "disconnect", "model_unavailable", "invalid_input", "transport")
            else "skipped",
            reason=reason,
            **inputs,
            inputSha256=hashed,
            referencePx=bars[-1]["close"] if complete else None,
            referenceTimeMs=end if complete else None,
            pairedSampleId=paired,
            **INELIGIBLE,
            exclusionReasons=["research_review_required"]
            + (["outside_original_domain"] if sym not in SWAPS else []),
            **stats,
            missingReasons={k: failed or "not_applicable" for k, v in inputs.items() if v is None},
        )
        if pred is None:
            return row, None
        p, r = pred
        pid = uid()
        prediction = self.put(
            "prediction",
            sym,
            src,
            sampleId=sample,
            predictionId=pid,
            **({"shadow02": shadow} if shadow is not None else {}),
            modelId="A",
            modelVersion="0.1.0",
            trigger=trigger,
            inputVersion=version,
            scheduledAtMs=t,
            cutoffMs=cutoff,
            generatedMonoNs=None if native else str(generated_mono),
            domain=row["domain"],
            modelScope=list(SWAPS),
            **INELIGIBLE,
            weightsSha256=three.WEIGHTS,
            inputSha256=hashed,
            inferenceMode="offline" if self.mode == "replay" else "live" if native else "shadow",
            generatedAtMs=generated,
            pUp=p,
            probabilityClass="up" if p >= 0.5 else "non_up",
            directionScore=p - 0.5,
            directionSpec="probability_threshold_0.5",
            independentDirection=None,
            missingReasons={"independentDirection": "no_independent_head"},
            direction="up" if p >= 0.5 else "non_up",
            expectedReturnBps=r,
            effectiveModelId="A",
            fallbackReason=stats["fallbackReason"],
        )
        if self.issuing is not None:
            self.issuing.append(prediction)
        for label, start in ((GRID, t), (GENERATED, generated)):
            if label == GRID and (native or trigger != "grid"):
                continue
            q = None
            if label == GENERATED and sym in SWAPS and src == self.source:
                q = self.endpoint(sym, start)
            item = {
                "instId": sym,
                "marketSource": src,
                "sampleId": sample,
                "predictionId": pid,
                "labelSpec": label,
                "targetStartMs": start,
                "targetEndMs": start + STEP,
                "generatedAtMs": generated,
                "start": q,
            }
            self.label(item, "pending", q, None, "awaiting_end")
        return row, pid

    def endpoint(self, sym, g):
        return self.put("quote", sym, key=g, **self.books.at(sym, g, endpoint=True))

    def label(self, item, status, a, b, reason):
        spec = item["labelSpec"]
        grid = spec == GRID
        key = "barId" if grid else "quoteId"

        def price(x):
            if not x:
                return None
            if grid:
                return x["close"]
            if x["snapshotValid"]:
                return format(mid(x), "f")

        start, end = price(a), price(b)
        rev = item.get("revision", 0) + 1
        result = (
            outcome(start, end)
            if status == "mature"
            else {"returnBps": None, "labelUp": None, "isFlat": None}
        )
        identity = {
            k: v
            for k, v in item.items()
            if k in ("sampleId", "predictionId", "labelSpec", "targetStartMs", "targetEndMs")
        }
        event = self.put(
            "label",
            item["instId"],
            item["marketSource"],
            **identity,
            startPx=start,
            endPx=end,
            startSourceId=a[key] if a else None,
            endSourceId=b[key] if b else None,
            priceSpec="confirmed_swap_1m_close" if grid else "ready_swap_mid",
            availableAtMs=self.clock() if status == "mature" else None,
            status=status,
            revision=rev,
            supersedes=item.get("last"),
            reason=reason,
            generatedDelayMs=item["generatedAtMs"] - item["targetStartMs"],
            **INELIGIBLE,
            **result,
        )
        item.update(
            revision=rev,
            last=event["eventId"],
            status=status,
            ids=[event["startSourceId"], event["endSourceId"]],
        )
        if status == "pending" or grid:
            self.db.execute(
                "INSERT OR REPLACE INTO todo VALUES(?,?,?,?,?)",
                (item["sampleId"], spec, item["targetEndMs"], encode(item), status),
            )
        else:
            self.db.execute("DELETE FROM todo WHERE sample=? AND spec=?", (item["sampleId"], spec))

    def resolve(self, item):
        end = item["targetEndMs"]
        at = self.clock()
        if end > at:
            return
        sym, src = item["instId"], item["marketSource"]
        if item["labelSpec"] == GRID:
            a, b = (self.public_bar(sym, src, k - MINUTE, at + 1) for k in (end - STEP, end))
            ids = [x["barId"] if x else None for x in (a, b)]
            if a and b and all(D(x["volume"]) > 0 for x in (a, b)):
                if ids != item.get("ids") or item["status"] != "mature":
                    self.label(item, "mature", a, b, None)
            elif (at - end >= 120000 or item["status"] == "mature") and (
                item["status"] != "missing" or ids != item["ids"]
            ):
                self.label(item, "missing", a, b, "zero_volume" if a and b else "missing_bar")
        else:
            a = item["start"]
            b = (
                self.endpoint(sym, end)
                if a and src == self.source and a["sessionId"] == self.sid
                else None
            )
            if not a or not b or not a["snapshotValid"] or not b["snapshotValid"]:
                self.label(item, "missing", a, b, "endpoint_unavailable")
            elif a["clockSegment"] != b["clockSegment"] or a["connectionId"] != b["connectionId"]:
                self.label(item, "invalid", a, b, "continuity")
            else:
                self.label(item, "mature", a, b, None)

    def settle(self):
        observation.settle(self)
        at = self.clock()
        for (body,) in self.db.execute(
            "SELECT body FROM todo WHERE (status='pending' AND due<=?) OR (status='missing' AND due BETWEEN ? AND ?)",
            (at, at - 40 * MINUTE, at),
        ).fetchall():
            self.resolve(json.loads(body))
