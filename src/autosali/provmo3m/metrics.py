"""分母以计划点及全部有证据预测计算，不按成交筛样本。"""

import itertools
from collections import Counter, defaultdict
from math import log, sqrt

from . import DAY, STEP, SWAPS
from .schedule import CONTRACT, LEAD, clock_valid, timing
from .tape import GRID


def fraction(x, n):
    return x / n if n else None


def bins(sample):
    c = sample["inputCloses"]
    if not c:
        return "unknown", "unknown"
    v = list(map(float, c))
    past = v[-1] / v[-4] - 1
    vol = sqrt(sum((b / a - 1) ** 2 for a, b in itertools.pairwise(v)) / 30)
    return ("up" if past > 0 else "flat" if past == 0 else "down"), (
        "lt10bp" if vol < 0.001 else "ge10bp"
    )


def grouped(pairs):
    groups = defaultdict(Counter)
    for sample, pred, label, state in pairs:
        p = pred["pUp"]
        y = int(label["labelUp"])
        direct = pred["direction"] == "up"
        seen = p >= 0.5
        ret = label["returnBps"]
        side = (
            1
            if pred["expectedReturnBps"] > 10 and p >= 0.55
            else -1
            if pred["expectedReturnBps"] < -10 and p <= 0.45
            else 0
        )
        trend, vol = bins(sample)
        spread = sample.get("inputSpreadBps")
        attrs = {
            "instId": sample["instId"],
            "source": sample["marketSource"],
            "input": sample["inputSpec"],
            "latency": state,
            "confidence": "weak" if abs(p - 0.5) < 0.05 else "strong",
            "past180": trend,
            "volatility": vol,
            "spread": "unknown" if spread is None else "lt5bp" if spread < 5 else "ge5bp",
            "blockUtcMs": str(sample["scheduledAtMs"] // 3600000 * 3600000),
        }
        for field, value in {"all": "all", **attrs}.items():
            key = (
                pred["modelId"],
                pred["modelVersion"],
                pred["weightsSha256"],
                sample.get("inputVersion", "legacy"),
                sample["trigger"],
                label["labelSpec"],
                sample["inputSpec"],
                sample["marketSource"],
                sample["domain"],
                field,
                value,
            )
            g = groups[key]
            g["n"] += 1
            g["bs"] += (p - y) ** 2
            g["loss"] -= log(max(1e-15, p if y else 1 - p))
            g["error"] += (pred["expectedReturnBps"] - ret) ** 2
            g["correct"] += seen == y
            g["tp" if y and direct else "fn" if y else "fp" if direct else "tn"] += 1
            g["trades"] += bool(side)
            g["net"] += side * ret - 10 * abs(side)
    out = []
    for k, g in sorted(groups.items()):
        n = g["n"]
        out.append(
            dict(
                zip(
                    (
                        "modelId",
                        "modelVersion",
                        "weightsSha256",
                        "inputVersion",
                        "trigger",
                        "labelSpec",
                        "inputSpec",
                        "marketSource",
                        "domain",
                        "field",
                        "value",
                    ),
                    k,
                    strict=True,
                )
            )
            | {
                "n": n,
                "brier": g["bs"] / n,
                "logLoss": g["loss"] / n,
                "probabilityAccuracy": g["correct"] / n,
                "directionAccuracy": (g["tp"] + g["tn"]) / n,
                "upRecall": fraction(g["tp"], g["tp"] + g["fn"]),
                "confusion": {a: g[a] for a in ("tp", "fp", "tn", "fn")},
                "returnRMSEBps": sqrt(g["error"] / n),
                "comparisonTrades": g["trades"],
                "comparisonNetBpsPerSample": g["net"] / n,
                "noTradeBps": 0,
                "corrected": None,
                "newErrors": None,
                "missingReasons": {
                    "corrected": "no_challenger",
                    "newErrors": "no_challenger",
                    **({"upRecall": "no_ups"} if not g["tp"] + g["fn"] else {}),
                },
            }
        )
    return out


def coverage(samples, labels, start, cutoff):
    report = {}
    for sym in SWAPS:
        day = [
            s
            for s in samples.values()
            if s["instId"] == sym
            and s["inputSpec"] == "lag1_31"
            and start <= s["scheduledAtMs"] < start + DAY
        ]
        grid = [s for s in day if s["trigger"] == "grid"]
        ok = [s for s in grid if s["status"] == "ok"]
        due = [s for s in ok if s["scheduledAtMs"] + STEP <= cutoff]
        counts = Counter(labels.get((s["sampleId"], GRID), {}).get("status", "pending") for s in ok)
        fb = sum(s["fallback"] for s in ok)
        elapsed = elapsed_grids(start, cutoff)
        report[sym] = {
            "planned": 480,
            "elapsed": elapsed,
            "downtime": max(0, elapsed - len({s["scheduledAtMs"] for s in grid})),
            "startup": len(day) - len(grid),
            "skipped": sum(s["status"] == "skipped" for s in grid),
            "failed": sum(s["status"] == "failed" for s in grid),
            "success": len(ok),
            "fallback": fb,
            "fallbackRate": fraction(fb, len(ok)),
            "fallbackPass": bool(ok) and fb / len(ok) <= 0.05,
            "due": len(due),
            "mature": counts["mature"],
            "pending": counts["pending"],
            "missing": counts["missing"] + counts["invalid"],
            "maturityRate": fraction(counts["mature"], len(due)),
            "challengerPairs": 0,
            "validBasisInputs": len(ok) - fb,
            "validPairs": sum(
                not s["fallback"]
                and labels.get((s["sampleId"], GRID), {}).get("status") == "mature"
                for s in ok
            ),
        }
    return report


RESEARCH = {"sample", "plan", "candidate_input", "prediction", "seal", "label"}


def elapsed_grids(start, cutoff):
    return min(DAY // STEP, max(0, (cutoff + LEAD - start) // STEP + 1))


def quantiles(values):
    """按最近秩计算，保留相对目标的负延迟。"""
    values = sorted(values)
    return {f"p{p}": values[(len(values) * p - 1) // 100] if values else None for p in (50, 95, 99)}


def count_grids(grids):
    counts = Counter()
    reasons = Counter()
    delays = defaultdict(list)
    targets, complete = set(), set()
    for plan, sample, pred, receipt, label, candidate, state in grids:
        t = plan["scheduledAtMs"]
        targets.add(t)
        counts["recorded"] += 1
        if sample.get("reason"):
            reasons[sample["reason"]] += 1
        if not pred:
            # 离线截点可能切在样本写入与预测写入之间。
            if sample["status"] == "ok":
                counts["unsealed"] += 1
                counts["pending"] += 1
            else:
                counts[sample["status"]] += 1
            continue
        counts[state] += 1
        delays["generationFromCutoff"].append(pred["generatedAtMs"] - plan["cutoffMs"])
        delays["generationFromTarget"].append(pred["generatedAtMs"] - t)
        if receipt:
            delays["sealFromTarget"].append(receipt["sealedAtMs"] - t)
            delays["commit"].append(receipt["sealedAtMs"] - pred["writtenAtMs"])
        status = label.get("status", "pending")
        counts["missing" if status == "invalid" else status] += 1
        if status == "mature":
            delays["availabilityFromEnd"].append(label["availableAtMs"] - t - STEP)
        elif label.get("reason"):
            reasons[label["reason"]] += 1
        if state != "on_time":
            continue
        if status == "mature":
            counts["completePairs"] += 1
            complete.add(t)
            if pred.get("shadow02"):
                counts["challengerPairs"] += 1
        if (
            candidate
            and candidate["status"] == "ready"
            and candidate["legs"][SWAPS[0]]["barIds"][-31:] == sample["barIds"]
        ):
            counts["pairedInputs"] += 1
            counts["pairedMature"] += status == "mature"
    return {
        "recorded": counts["recorded"],
        "distinctTargets": len(targets),
        "onTime": counts["on_time"],
        "late": counts["late"],
        "unsealed": counts["unsealed"],
        "invalidClock": counts["invalid_clock"],
        "skipped": counts["skipped"],
        "failed": counts["failed"],
        "mature": counts["mature"],
        "pending": counts["pending"],
        "missing": counts["missing"],
        "completePairs": counts["completePairs"],
        "completeTargets": len(complete),
        "pairedInputs": counts["pairedInputs"],
        "pairedMature": counts["pairedMature"],
        "challengerPairs": counts["challengerPairs"],
        "reasons": dict(reasons),
        "latencyMs": {
            k: quantiles(delays[k])
            for k in (
                "generationFromCutoff",
                "generationFromTarget",
                "sealFromTarget",
                "commit",
                "availabilityFromEnd",
            )
        },
    }


def summary(rows, start, cutoff):
    """仅以截止时可见的事件计算，目标日按计划时间划分。"""
    by_type = defaultdict(dict)
    labels = {}
    for r in rows:
        if r["writtenAtMs"] > cutoff or r["type"] not in RESEARCH:
            continue
        sid = r["sampleId"]
        if r["type"] != "label":
            by_type[r["type"]][sid] = r
            continue
        key = sid, r["labelSpec"]
        if (r["availableAtMs"] or 0) <= cutoff and r["revision"] > labels.get(key, {}).get(
            "revision", 0
        ):
            labels[key] = r

    samples = {
        k: r for k, r in by_type["sample"].items() if start <= r["scheduledAtMs"] < start + DAY
    }
    groups = defaultdict(list)
    keys, states = set(), {}
    duplicates = legacy = 0
    for sid, s in samples.items():
        if s["trigger"] != "grid" or s.get("clockContract") != CONTRACT:
            legacy += s["trigger"] == "grid"
            continue
        plan = by_type["plan"].get(sid)
        if not plan:
            continue
        group = tuple(
            plan[k]
            for k in (
                "instId",
                "marketSource",
                "modelId",
                "modelVersion",
                "weightsSha256",
                "inputVersion",
            )
        )
        k = (*group, plan["scheduledAtMs"])
        if k in keys:
            duplicates += 1
            continue
        keys.add(k)
        pred = by_type["prediction"].get(sid)
        receipt = by_type["seal"].get(sid)
        state = timing(s, pred, receipt)
        clock = plan["clock"] or {}
        if (
            pred
            and receipt
            and (not clock.get("readyUtcNs") or not clock_valid(clock, plan["cutoffMs"]))
        ):
            state = "invalid_clock"
        states[sid] = state
        groups[group].append(
            (
                plan,
                s,
                pred,
                receipt,
                labels.get((sid, GRID), {}),
                by_type["candidate_input"].get(sid),
                state,
            )
        )
    elapsed = elapsed_grids(start, cutoff)
    grids = list(itertools.chain.from_iterable(groups.values()))
    audit = {
        "contract": CONTRACT,
        "leadMs": LEAD,
        "planned": DAY // STEP * len(SWAPS),
        "elapsed": elapsed * len(SWAPS),
        "unobserved": max(0, elapsed * len(SWAPS) - len({(k[0], k[-1]) for k in keys})),
        "duplicates": duplicates,
        "legacy": legacy,
        "startup": sum(s["trigger"] == "startup" for s in samples.values()),
        "native": sum(s["inputSpec"] == "native" for s in samples.values()),
        "attempted": len(grids) + duplicates,
        **count_grids(grids),
        "groups": [
            dict(
                zip(
                    (
                        "instId",
                        "marketSource",
                        "modelId",
                        "modelVersion",
                        "weightsSha256",
                        "inputVersion",
                    ),
                    key,
                    strict=True,
                )
            )
            | count_grids(items)
            for key, items in sorted(groups.items())
        ],
    }
    strict, diagnostics = [], []
    for (sid, spec), label in labels.items():
        pred = by_type["prediction"].get(sid)
        if not (
            sid in samples
            and pred
            and label["status"] == "mature"
            and pred["predictionId"] == label["predictionId"]
        ):
            continue
        state = states.get(sid, "outside_grid")
        group = strict if state == "on_time" and spec == GRID else diagnostics
        group.append((samples[sid], pred, label, state))
    shadow_pairs = [(p, y) for _, p, y, _ in strict if p.get("shadow02")]
    covered = coverage(samples, labels, start, cutoff)
    covered[SWAPS[0]]["challengerPairs"] = len(shadow_pairs)
    return {
        "coverage": covered,
        "clockAudit": audit,
        "pendingLabels": sum(
            l["status"] == "pending" and sid in samples for (sid, _), l in labels.items()
        ),
        "metrics": grouped(strict),
        "diagnosticMetrics": grouped(diagnostics),
        "comparison": "55/45 + same-direction >10bp, flat otherwise, 10bp once per round trip, no compounding; shadow only",
        "pairing": "same BTC target and cutoff; A with nested 0.2 shadow"
        if shadow_pairs
        else "same sampleId, input, source and labelSpec; A only",
        "eligibility": "not_assessed",
    }
