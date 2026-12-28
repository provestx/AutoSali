"""分母以计划点及全部有证据预测计算，不按成交筛样本。"""

import itertools
from collections import Counter, defaultdict
from math import log, sqrt

from . import DAY, STEP, SWAPS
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
    for sample, pred, label in pairs:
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
            "latency": "late" if pred["generatedAtMs"] > sample["scheduledAtMs"] else "on_time",
            "confidence": "weak" if abs(p - 0.5) < 0.05 else "strong",
            "past180": trend,
            "volatility": vol,
            "spread": "unknown" if spread is None else "lt5bp" if spread < 5 else "ge5bp",
            "blockUtcMs": str(sample["scheduledAtMs"] // 3600000 * 3600000),
        }
        for field, value in {"all": "all", **attrs}.items():
            key = (
                pred["modelId"],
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


def summary(rows, start, cutoff):
    samples = {r["sampleId"]: r for r in rows if r["type"] == "sample"}
    preds = {r["predictionId"]: r for r in rows if r["type"] == "prediction"}
    labels = {}
    for r in rows:
        if r["type"] == "label":
            k = (r["sampleId"], r["labelSpec"])
            if labels.get(k, {}).get("revision", 0) < r["revision"]:
                labels[k] = r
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
        elapsed = min(480, max(0, (cutoff - start) // STEP + 1))
        report[sym] = {
            "planned": 480,
            "elapsed": elapsed,
            "downtime": elapsed - len(grid),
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
    pairs = [
        (samples[l["sampleId"]], preds[l["predictionId"]], l)
        for l in labels.values()
        if l["status"] == "mature" and l["sampleId"] in samples and l["predictionId"] in preds
    ]
    return {
        "coverage": report,
        "pendingLabels": sum(l["status"] == "pending" for l in labels.values()),
        "metrics": grouped(pairs),
        "comparison": "55/45 + same-direction >10bp, flat otherwise, 10bp once per round trip, no compounding; shadow only",
        "pairing": "same sampleId, input, source and labelSpec; A only",
        "eligibility": "not_assessed",
    }
