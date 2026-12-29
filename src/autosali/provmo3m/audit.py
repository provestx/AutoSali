"""只读复核 UTC 日包。仅保留目标日所需的分钟及端点，不读取账户、模型或模拟日志。"""

import hashlib
import json
import math
from collections import defaultdict
from decimal import Decimal
from zipfile import ZipFile

from .. import demo_three
from . import DAY, MINUTE, NS, PUBLIC, ROOT, SCHEMA, STEP, SWAPS, digest, encode
from .evidence import mid, outcome, usable
from .export import interval, safe, verify
from .metrics import RESEARCH, summary
from .schedule import CANDIDATE, CONTRACT, INELIGIBLE, LAGGED, LEAD, LENGTHS
from .tape import FIELDS, GENERATED, GRID

CANDIDATE_FIELDS = (
    "inputVersion",
    "scheduledAtMs",
    "cutoffMs",
    "inputEndExclusiveMs",
    "volumeUnit",
    "legs",
)


def check(ok):
    if not ok:
        raise ValueError("研究事件或来源证据不一致")


def aligned(row, other, *fields):
    check(all(row[k] == other[k] for k in ("instId", "marketSource", "sampleId", *fields)))


def candle(bar, sym, source, opened, by_ns):
    check(
        bar["instId"] == sym
        and bar["marketSource"] == source
        and bar["channel"] == "history-candles"
        and bar["source"] == "OKX"
        and bar["confirm"] is True
        and bar["openMs"] == bar["exchangeTsMs"] == opened
        and bar["endExclusiveMs"] == opened + MINUTE
        and (opened + MINUTE) * NS <= int(bar["recvUtcNs"]) <= int(bar["readyUtcNs"]) <= by_ns
        and 0 < int(bar["recvMonoNs"]) <= int(bar["readyMonoNs"])
        and bar["volumeUnit"] == "contracts"
        and Decimal(bar["volume"]) > 0
        and 0 < Decimal(bar["low"]) <= Decimal(bar["close"]) <= Decimal(bar["high"])
        and Decimal(bar["low"]) <= Decimal(bar["open"]) <= Decimal(bar["high"])
    )


def history(market, s, inputs, sym, count):
    check(len(inputs["barIds"]) == count)
    bars = [market[key] for key in inputs["barIds"]]
    for i, b in enumerate(bars):
        opened = s["inputEndExclusiveMs"] - (count - i) * MINUTE
        candle(b, sym, s["marketSource"], opened, s["cutoffMs"] * NS)
        check(b["sessionId"] == s["sessionId"])
    check(
        inputs["inputCloses"] == [b["close"] for b in bars]
        and inputs["inputVolumes"] == [b["volume"] for b in bars]
    )
    return max(int(b["readyUtcNs"]) for b in bars)


def validate_candidate(market, s, row):
    aligned(s, row, "sessionId", "scheduledAtMs", "cutoffMs", "inputEndExclusiveMs", "volumeUnit")
    check(
        row["modelId"] == "F15"
        and row["inputVersion"] == CANDIDATE
        and type(row["inferencePerformed"]) is bool
        and set(row["legs"]) == set(SWAPS)
    )
    if row["status"] == "ready":
        check(row["inputSha256"] == digest({k: row[k] for k in CANDIDATE_FIELDS}))
        for sym, count in LENGTHS.items():
            leg = row["legs"][sym]
            check(leg["count"] == leg["required"] == count)
            history(market, s, leg, sym, count)
        if s["barIds"]:
            check(row["legs"][SWAPS[0]]["barIds"][-31:] == s["barIds"])
    else:
        check(row["status"] == "unavailable" and row["reason"] and row["inputSha256"] is None)


def validate_prediction(s, plan, pred, seal):
    aligned(
        s,
        pred,
        "sessionId",
        "scheduledAtMs",
        "cutoffMs",
        "inputVersion",
        "inputSha256",
        "generatedAtMs",
        "trigger",
    )
    aligned(plan, pred, "modelId", "modelVersion", "weightsSha256")
    direction = "up" if pred["pUp"] >= 0.5 else "non_up"
    check(
        s["inputSha256"]
        and s["status"] == "ok"
        and 0 <= pred["pUp"] <= 1
        and pred["direction"] == pred["probabilityClass"] == direction
        and pred["independentDirection"] is None
        and math.isfinite(pred["expectedReturnBps"])
        and pred["modelScope"] == list(SWAPS)
    )
    if seal:
        aligned(
            pred, seal, "sessionId", "predictionId", "scheduledAtMs", "cutoffMs", "generatedAtMs"
        )
        check(
            seal["predictionWrittenAtMs"] == pred["writtenAtMs"]
            and seal["sealedAtMs"] == seal["confirmedAtMs"]
            and int(seal["confirmedMonoNs"]) >= int(pred["generatedMonoNs"])
            and seal["predictionSha256"] == hashlib.sha256(encode(pred)).hexdigest()
        )


def validate_label(market, pred, label):
    aligned(pred, label, "predictionId")
    grid = label["labelSpec"] == GRID
    start = pred["scheduledAtMs"] if grid else pred["generatedAtMs"]
    end = start + STEP
    check(
        label["labelSpec"] in (GRID, GENERATED)
        and label["targetStartMs"] == start
        and label["targetEndMs"] == end
    )
    if label["status"] != "mature":
        check(
            label["status"] in ("pending", "invalid", "missing")
            and label["reason"]
            and label["labelUp"] is None
            and label["isFlat"] is None
            and label["returnBps"] is None
        )
        return
    available = label["availableAtMs"]
    check(end <= available <= label["writtenAtMs"])
    a, b = (market[label[k]] for k in ("startSourceId", "endSourceId"))
    for point, target, price in ((a, start, "startPx"), (b, end, "endPx")):
        if grid:
            candle(
                point,
                pred["instId"],
                pred["marketSource"],
                target - MINUTE,
                (available + 1) * NS - 1,
            )
            check(point["close"] == label[price])
        else:
            check(
                point["instId"] == pred["instId"]
                and point["marketSource"] == pred["marketSource"]
                and point["channel"] == "books5"
                and point["endpointMs"] == target
                and point["sessionId"] == pred["sessionId"]
                and point["snapshotValid"]
                and not usable(point, target)
                and mid(point) == Decimal(label[price])
            )
    if not grid:
        check(a["connectionId"] == b["connectionId"] and a["clockSegment"] == b["clockSegment"])
    check(all(label[k] == v for k, v in outcome(label["startPx"], label["endPx"]).items()))


def validate(market, s, events, labels, *, partial):
    plan = events["plan"]
    aligned(
        s,
        plan,
        "scheduledAtMs",
        "cutoffMs",
        "sessionId",
        "clockContract",
        "inputVersion",
        "trigger",
        "reason",
    )
    t = s["scheduledAtMs"]
    check(
        t % STEP == 0
        and s["cutoffMs"] == t - LEAD
        and s["inputEndExclusiveMs"] == t - MINUTE
        and s["inputStartMs"] == t - 32 * MINUTE
        and s["instId"] in SWAPS
        and s["inputVersion"] == LAGGED
        and s["volumeUnit"] == "contracts"
        and s["marketSource"] in (PUBLIC, "replay")
        and plan["modelId"] == "A"
        and plan["modelVersion"] == "0.1.0"
        and plan["weightsSha256"] == demo_three.WEIGHTS
    )
    if s["inputSha256"]:
        check(s["inputSha256"] == digest({k: s[k] for k in FIELDS}))
        check(history(market, s, s, s["instId"], 31) == int(s["lastInputReadyUtcNs"]))
    if s["instId"] == SWAPS[0] and ("candidate_input" in events or not partial):
        validate_candidate(market, s, events["candidate_input"])
    pred = events.get("prediction")
    if not pred:
        check(
            "seal" not in events and not labels and (partial or s["status"] != "ok" and s["reason"])
        )
        return
    validate_prediction(s, plan, pred, events.get("seal"))
    if "shadow02" in pred:
        from ..updates.simulation import PACKAGE, WEIGHTS

        shadow = pred["shadow02"]
        full = shadow["modelId"] == "F15-C4"
        candidate = events.get("candidate_input")
        check(
            s["instId"] == SWAPS[0]
            and pred["trigger"] == "grid"
            and shadow["modelId"] in ("F15-R", "F15-C4")
            and shadow["modelVersion"] == "0.2"
            and shadow["weightsSha256"] == WEIGHTS
            and shadow["packageSha256"] == PACKAGE
            and shadow["executionEnabled"] is shadow["signalQualified"] is False
            and shadow["horizonSec"] == 180
            and s["cutoffMs"]
            <= pred["generatedAtMs"]
            <= shadow["generatedAtMs"]
            <= pred["writtenAtMs"]
            and shadow["generatedAtMs"] < s["scheduledAtMs"]
            and shadow["referencePUp"] == pred["pUp"]
            and 0 <= shadow["pUp"] <= 1
            and shadow["rawUp"] is (shadow["pUp"] >= 0.5)
            and type(shadow["independentUp"]) is bool
            and all(
                type(shadow[k]) is int and abs(shadow[k]) <= 10
                for k in ("balanceBefore", "balanceAfter")
            )
            and shadow["balanceAfter"] - shadow["balanceBefore"]
            == int(shadow["independentUp"]) - int(pred["pUp"] >= 0.5)
        )
        if full:
            check(
                candidate
                and candidate["status"] == "ready"
                and candidate["inferencePerformed"]
                and shadow["candidateInputSha256"] == candidate["inputSha256"]
            )
        else:
            check(
                shadow["independentUp"] is (pred["pUp"] >= 0.5)
                and "candidateInputSha256" not in shadow
                and candidate
                and candidate["status"] == "unavailable"
                and not candidate["inferencePerformed"]
            )
    elif "candidate_input" in events:
        check(not events["candidate_input"]["inferencePerformed"])
    previous = {}
    for label in labels:
        spec = label["labelSpec"]
        prior = previous.get(spec, {})
        check(
            label["revision"] == prior.get("revision", 0) + 1
            and label["supersedes"] == prior.get("eventId")
        )
        validate_label(market, pred, label)
        previous[spec] = label
    check(partial or set(previous) == {GRID, GENERATED})


def read(z, prefix, stream, cutoff):
    with z.open(prefix + stream + ".jsonl") as lines:
        for line in lines:
            row = json.loads(line)
            if row["writtenAtMs"] <= cutoff:
                check(row["schemaVersion"] == SCHEMA)
                yield row


def audit(path, day, through=None):
    manifest = verify(path, day)
    start = interval(day)
    cutoff = manifest["cutoffMs"] if through is None else through
    check(
        0 < cutoff <= manifest["cutoffMs"]
        and manifest["trainingEligible"] is False
        and manifest["independentEligible"] is False
        and manifest["demoIncluded"] is False
    )
    prefix = f"{ROOT}/{day}/"
    events = defaultdict(dict)
    labels = defaultdict(list)
    wanted, market = set(), {}
    partial = cutoff < manifest["cutoffMs"]
    with ZipFile(path) as z:
        rows = [
            r
            for stream in ("events", "labels")
            for r in read(z, prefix, stream, cutoff)
            if r["type"] in RESEARCH and (r.get("availableAtMs") or 0) <= cutoff
        ]
        selected = {
            r["sampleId"]
            for r in rows
            if r["type"] == "sample"
            and r.get("clockContract") == CONTRACT
            and r["trigger"] == "grid"
            and start <= r["scheduledAtMs"] < start + DAY
        }
        for r in rows:
            sid = r["sampleId"]
            if sid not in selected:
                continue
            safe(r)
            check(all(r[k] is False for k in INELIGIBLE))
            if r["type"] == "label":
                labels[sid].append(r)
                wanted.update(r[k] for k in ("startSourceId", "endSourceId") if r[k])
            else:
                check(r["type"] not in events[sid])
                events[sid][r["type"]] = r
                wanted.update(r.get("barIds") or ())
                for leg in r.get("legs", {}).values():
                    wanted.update(leg["barIds"])
        for item in read(z, prefix, "market", cutoff):
            key = item.get("barId") or item.get("quoteId")
            if key in wanted:
                check(key not in market)
                market[key] = item
    for sid, group in events.items():
        validate(market, group["sample"], group, labels[sid], partial=partial)
    report = summary(rows, start, cutoff)
    if not partial and "clockAudit" in manifest:
        check(report["clockAudit"] == manifest["clockAudit"])
    return {
        "day": day,
        "cutoffMs": cutoff,
        "checkedSamples": len(events),
        "clockAudit": report["clockAudit"],
        "metrics": report["metrics"],
        **INELIGIBLE,
    }
