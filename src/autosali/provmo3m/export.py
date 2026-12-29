"""从本地 WAL 快照分行导出。保留 UTC 日及关联的边界证据，模拟反馈不进研究包。"""

import hashlib
import json
import os
import tempfile
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from .. import demo_history, demo_three
from ..updates import unified
from . import (
    DAY,
    MINUTE,
    PRODUCTS,
    PUBLIC,
    ROOT,
    SCHEMA,
    STEP,
    SWAPS,
    dayof,
    digest,
    encode,
    missing,
    now,
)
from .metrics import RESEARCH, summary
from .schedule import CONTRACT, LEAD
from .tape import FEATURE, FIELDS, checked, database

CONFIG = {
    "gridMs": STEP,
    "clockContract": CONTRACT,
    "leadMs": LEAD,
    "historySeconds": 180,
    "requiredHistory": 144,
    "minSigmaBp": "0.01",
    "maxAgeMs": 2000,
    "pairSkewMs": 1000,
    "clip": 4,
    "market": "books5",
    "bar": "1m",
    "lagMinutes": 1,
}
FILES = ("events", "market", "labels", "health")
FORBIDDEN = {
    "uid",
    "mainUid",
    "account",
    "accountId",
    "clOrdId",
    "ordId",
    "tradeId",
    "secret",
    "key",
    "passphrase",
    "wallet",
    "token",
    "balance",
    "equity",
    "available",
    "headers",
    "response",
    "orderId",
    "fillId",
}


def safe(x):
    if isinstance(x, dict):
        if x.keys() & FORBIDDEN:
            raise ValueError("研究字段未通过检查")
        for v in x.values():
            safe(v)
    if isinstance(x, list):
        for v in x:
            safe(v)


def interval(day):
    d = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=UTC)
    if d.date().isoformat() != day:
        raise ValueError
    return int(d.timestamp()) * 1000


def snapshots(db, start, end, through, stream):
    # UTC 零点的计划会提前一天写入。补齐关联前序事件、端点及迟到的分钟修订。
    if stream == "market":
        # 分别走时间和合约索引。去重、排序只涉及行号，避免历日行情正文进入临时排序表。
        query = """SELECT body,sha FROM event WHERE rowid IN (
          SELECT rowid FROM event WHERE stream=? AND at>=? AND at<?
          UNION ALL
          SELECT rowid FROM event WHERE kind='bar1m' AND symbol IN (?,?)
          AND src IN (?, 'replay') AND k>=? AND k<?) ORDER BY rowid"""
        args = (
            stream,
            start - 65 * MINUTE,
            end + 6 * MINUTE,
            *SWAPS,
            PUBLIC,
            start - 62 * MINUTE,
            end + STEP,
        )
    elif stream in ("events", "labels"):
        query = """SELECT body,sha FROM event WHERE stream=? AND (at>=? AND at<? OR ref IN
         (SELECT ref FROM event WHERE kind='sample' AND (at>=? AND at<? OR k>=? AND k<?)))
         ORDER BY rowid"""
        args = (stream, start, end, start, end, start, end)
    else:
        query = "SELECT body,sha FROM event WHERE stream=? AND at>=? AND at<? ORDER BY rowid"
        args = (stream, start, end)
    for body, sha in db.execute(query, args):
        r = checked(body, sha)
        if r["writtenAtMs"] <= through:
            if stream != "demo":
                safe(r)
            yield r, body + b"\n"


def write_member(out, rows, observe, start, end):
    h = hashlib.sha256()
    size = n = context = 0
    first = last = None
    for r, b in rows:
        t = r["writtenAtMs"]
        if not start <= t < end:
            context += 1
        first = t if first is None else min(first, t)
        last = t if last is None else max(last, t)
        n += 1
        size += len(b)
        h.update(b)
        observe(r)
        out.write(b)
    return missing(
        {
            "rows": n,
            "bytes": size,
            "sha256": h.hexdigest(),
            "firstMs": first,
            "lastMs": last,
            "contextRows": context,
        },
        "empty",
    )


def build(db, day, revision, through, z, demo):
    start = interval(day)
    end = start + DAY
    prefix = f"{ROOT}/{day}/"
    rows = []
    sessions = {}
    packages = set()
    totals = Counter()
    statuses = Counter()
    valid_quotes = 0
    products = {}
    observed = set(PRODUCTS)
    streams = []

    def observe(r):
        nonlocal valid_quotes
        t = r["writtenAtMs"]
        if start <= t < end:
            totals[r["type"]] += 1
            if r["type"] == "quote" and r["snapshotValid"]:
                valid_quotes += 1
            window = sessions.setdefault(r["sessionId"], [t, t])
            window[0] = min(t, window[0])
            window[1] = max(t, window[1])
        if r["type"] == "sample":
            observed.add(r["instId"])
        if r["type"] == "instrument":
            products[r["instId"]] = {k: r[k] for k in ("tickSize", "lotSize", "ctVal", "ctValCcy")}
        if r["type"] in RESEARCH:
            rows.append(r)
        if r["type"] == "health":
            statuses[r["status"]] += 1
            if r.get("packageSha256"):
                packages.add(r["packageSha256"])

    for stream in FILES:
        name = stream + ".jsonl"
        with z.open(prefix + name, "w", force_zip64=True) as out:
            entry = write_member(
                out, snapshots(db, start, end, through, stream), observe, start, end
            )
        streams.append(dict(path=name, **entry))
    if not totals and not any(
        r["type"] == "plan" and start <= r["scheduledAtMs"] < end for r in rows
    ):
        raise ValueError("所选 UTC 日暂无记录")
    local = write_member(
        demo, snapshots(db, start, end, through, "demo"), lambda r: None, start, end
    )
    for symbol in sorted(observed):
        if symbol not in products:
            prior = db.execute(
                "SELECT body,sha FROM event WHERE kind='instrument' AND symbol=? AND at<? ORDER BY at DESC LIMIT 1",
                (symbol, start),
            ).fetchone()
            if prior:
                instrument = checked(*prior)
                products[symbol] = {
                    k: instrument[k] for k in ("tickSize", "lotSize", "ctVal", "ctValCcy")
                }
                products[symbol]["observedAtMs"] = instrument["writtenAtMs"]
        if symbol not in products:
            products[symbol] = missing(
                dict.fromkeys(("tickSize", "lotSize", "ctVal", "ctValCcy")), "no_metadata"
            )
        else:
            missing(products[symbol])
    previous = db.execute(
        "SELECT max(at) FROM event WHERE at<? AND stream!='demo'", (start,)
    ).fetchone()[0]
    conf = summary(rows, start, through)
    manifest = missing(
        dict(
            schemaVersion=SCHEMA,
            day=day,
            startMs=start,
            endExclusiveMs=end,
            cutoffMs=through,
            exportRevision=revision,
            previousDay=dayof(previous) if previous else None,
            scope="UTC writtenAtMs + sampleId context, 65min pre-roll, 6min tail and bar revisions. clockAudit by scheduledAtMs",
            coverageBySession=sessions,
            sessions=sorted(sessions),
            softwareBuild=version("autosali"),
            captureConfig=CONFIG,
            captureSha256=digest(CONFIG),
            featureVersion=FEATURE,
            featureSha256=digest(FEATURE),
            products=products,
            clock={
                "source": "system UTC and monotonic, offset separately sampled",
                "resolutionNs": {
                    name: str(round(__import__("time").get_clock_info(name).resolution * 1e9))
                    for name in ("monotonic", "time")
                },
            },
            models={
                "3m": {"version": "0.1.0", "sha256": demo_three.WEIGHTS},
                "daily": {"version": "0.1", "sha256": demo_history.WEIGHTS, "used": False},
            },
            packages=sorted(packages),
            unifiedBuild=unified.BUILD if unified.PACKAGE in packages else None,
            optionalStreams={
                "depth5": False,
                "trade": False,
                "flow1s": False,
                "liquidation": False,
                "openInterest": False,
                "funding": False,
            },
            files=streams,
            counts=dict(totals),
            healthCounts=dict(statuses),
            validQuoteRows=valid_quotes,
            demoIncluded=False,
            trainingEligible=False,
            independentEligible=False,
            independent=False,
            **conf,
        )
    )
    z.writestr(prefix + "manifest.json", encode(manifest) + b"\n")
    return manifest, local


def verify(path, day):
    prefix = f"{ROOT}/{day}/"
    with ZipFile(path) as z:
        if sorted(z.namelist()) != sorted(
            [prefix + s + ".jsonl" for s in FILES] + [prefix + "manifest.json"]
        ):
            raise ValueError
        manifest = json.loads(z.read(prefix + "manifest.json"))
        if (
            manifest["schemaVersion"] != SCHEMA
            or manifest["day"] != day
            or [s["path"] for s in manifest["files"]] != [s + ".jsonl" for s in FILES]
        ):
            raise ValueError
        for meta in manifest["files"]:
            h = hashlib.sha256()
            n = size = 0
            with z.open(prefix + meta["path"]) as f:
                for b in f:
                    h.update(b)
                    size += len(b)
                    n += 1
                    if not b.endswith(b"\n"):
                        raise ValueError
            if (size, n, h.hexdigest()) != (meta["bytes"], meta["rows"], meta["sha256"]):
                raise ValueError
    return manifest


def ingest(path, day, db):
    """研究端本机重复导入检查。相同 ID 的冲突在事务内拒绝。"""
    manifest = verify(path, day)
    db.execute("CREATE TABLE IF NOT EXISTS imported(id TEXT PRIMARY KEY,body BLOB)")
    added = 0
    with db, ZipFile(path) as z:
        for f in manifest["files"]:
            with z.open(f"{ROOT}/{day}/{f['path']}") as lines:
                for b in lines:
                    r = json.loads(b)
                    safe(r)
                    if r["schemaVersion"] != SCHEMA:
                        raise ValueError
                    if (
                        r["type"] == "sample"
                        and r["inputSha256"]
                        and r["inputSha256"] != digest({k: r[k] for k in FIELDS})
                    ):
                        raise ValueError
                    key = r["eventId"]
                    old = db.execute("SELECT body FROM imported WHERE id=?", (key,)).fetchone()
                    if old and old[0] != b:
                        raise ValueError("同一事件内容冲突")
                    if not old:
                        db.execute("INSERT INTO imported VALUES(?,?)", (key, b))
                        added += 1
    return added


def save(home, day, dest):
    dest = Path(dest)
    if not dest.is_absolute() or dest.suffix != ".zip" or dest.is_symlink() or dest.exists():
        raise ValueError
    if not (home / ROOT / "journal.sqlite").exists():
        raise FileNotFoundError
    start = interval(day)
    with closing(database(home, True)) as db:
        if not db.execute(
            "SELECT 1 FROM event WHERE at>=? AND at<? OR kind='plan' AND k>=? AND k<? LIMIT 1",
            (start, start + DAY, start, start + DAY),
        ).fetchone():
            raise FileNotFoundError
        with db:
            revision = db.execute(
                "INSERT INTO export_revision VALUES(?,1) ON CONFLICT(day) DO UPDATE SET revision=revision+1 RETURNING revision",
                (day,),
            ).fetchone()[0]
        db.execute("BEGIN")
        db.execute("SELECT max(rowid) FROM event").fetchone()
        cutoff = now()
        local = home / ROOT / day
        local.mkdir(mode=0o700, exist_ok=True)
        if local.is_symlink() or local.stat().st_mode & 0o077:
            raise ValueError
        with (
            tempfile.TemporaryDirectory(dir=dest.parent) as work,
            tempfile.TemporaryDirectory(dir=local) as private,
        ):
            out = Path(work) / "pack.zip"
            demo = Path(private) / "demo.jsonl"
            with demo.open("xb") as f, ZipFile(out, "x", ZIP_DEFLATED, compresslevel=4) as z:
                manifest, feedback = build(db, day, revision, cutoff, z, f)
                f.flush()
                os.fsync(f.fileno())
            db.rollback()
            with out.open("rb") as f:
                os.fsync(f.fileno())
            if verify(out, day) != manifest:
                raise ValueError
            demo.chmod(0o600)
            out.chmod(0o600)
            demo.replace(local / "demo.jsonl")
            os.link(out, dest)
        return {
            "clock": {
                key: manifest["clockAudit"][key]
                for key in (
                    "recorded",
                    "onTime",
                    "late",
                    "failed",
                    "skipped",
                    "unsealed",
                    "invalidClock",
                    "pending",
                    "missing",
                    "completePairs",
                    "mature",
                    "unobserved",
                    "distinctTargets",
                    "pairedInputs",
                    "challengerPairs",
                )
            },
            "revision": revision,
            "cutoff": cutoff,
            "samples": manifest["counts"].get("sample", 0),
            "pending": manifest["pendingLabels"],
            "quotes": manifest["counts"].get("quote", 0),
            "localRows": feedback["rows"],
            "validQuotes": manifest["validQuoteRows"],
        }
