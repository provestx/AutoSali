"""ProvMO v0.1. Research on frozen historical samples only. Python 3.10+ standard library."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from itertools import groupby

NAME = "ProvMO"
VERSION = "0.1"
FEATURES = (
    "log_1h",
    "log_6h",
    "log_24h",
    "rms_24h",
    "up_fraction_24h",
    "range_position_24h",
)
STEPS = 256
STEP = 0.25
L2 = 0.01
CLIP = 6.0
EPS = 1e-12
HOUR = 3600000
DAY = 24 * HOUR
PARTS = ("fit24", "validation24", "holdout24", "forward26")


def _check(value, explanation):
    if not value:
        raise ValueError(explanation)


def _encode(obj):
    return (
        json.dumps(
            obj,
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
            separators=(",", ":"),
        )
        + "\n"
    ).encode()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _mean(values):
    return math.fsum(values) / len(values) if values else None


def _q(value):
    return None if value is None else round(value, 12)


def _features(c):
    _check(
        len(c) == 25
        and all(
            type(z) in (int, float) and 0 < z < 1e30 and math.isfinite(z) for z in c
        ),
        "invalid historical closes",
    )
    change = [math.log(c[i + 1] / c[i]) for i in range(24)]
    low, high = min(c), max(c)
    return (
        change[-1],
        math.log(c[-1] / c[-7]),
        math.log(c[-1] / c[0]),
        math.sqrt(math.fsum(v * v for v in change) / 24),
        sum(v > 0 for v in change) / 24,
        (c[-1] - low) / (high - low) - 0.5 if high > low else 0.0,
    )


def _design(x, center, scale):
    return (
        1.0,
        *(
            max(-CLIP, min(CLIP, (v - m) / s))
            for v, m, s in zip(x, center, scale, strict=True)
        ),
    )


def _sigmoid(x):
    if x >= 0:
        return 1 / (1 + math.exp(-x))
    e = math.exp(x)
    return e / (1 + e)


def _probability(w, x):
    return _sigmoid(math.fsum(a * b for a, b in zip(w, x, strict=True)))


def _loss(p, y):
    q = max(1e-15, min(1 - 1e-15, p))
    return -math.log(q) if y else -math.log1p(-q)


def _matched(samples, labels):
    _check(samples["part"] == labels["part"], "label split")
    for a, b in zip(samples["rows"], labels["rows"], strict=True):
        _check(a[:2] == b[:2], "label alignment")
        if a[2] == b[2] == "ok":
            yield a, b


def _train(samples, labels):
    _check(samples["part"] == labels["part"] == "fit24", "training split required")
    usable = list(_matched(samples, labels))
    raw = [_features(a[3:]) for a, _ in usable]
    y = [int(b[4] > b[3]) for _, b in usable]
    n = len(y)
    _check(n and 0 < sum(y) < n, "training classes missing")
    columns = list(zip(*raw, strict=True))
    means = [_q(_mean(v)) for v in columns]
    scales = [
        max(EPS, _q(math.sqrt(math.fsum((x - m) ** 2 for x in v) / n)))
        for m, v in zip(means, columns, strict=True)
    ]
    x = [_design(row, means, scales) for row in raw]
    cols = list(zip(*x, strict=True))
    w = [0.0] * 7
    for _ in range(STEPS):
        errors = [_probability(w, xx) - yy for xx, yy in zip(x, y, strict=True)]
        gradients = [
            math.fsum(a * b for a, b in zip(c, errors, strict=True)) / n
            + (L2 * w[j] if j else 0.0)
            for j, c in enumerate(cols)
        ]
        w = [v - STEP * g for v, g in zip(w, gradients, strict=True)]
    w = list(map(_q, w))
    return {
        "name": NAME,
        "version": VERSION,
        "kind": "pooled_binary_logistic_l2",
        "purpose": "offline_history_only",
        "input": "25 positive consecutive hourly closes t-26h to t-2h",
        "target": "close[t+23h] > open[t]",
        "output": "probability_up_24h",
        "features": list(FEATURES),
        "center": means,
        "scale": scales,
        "clip": CLIP,
        "intercept": w[0],
        "weights": w[1:],
        "fit": {
            "split": "fit24",
            "first": samples["first"],
            "stop": samples["stop"],
            "x_sha256": _sha(_encode(samples)),
            "y_sha256": _sha(_encode(labels)),
            "rows": n,
            "positives": sum(y),
            "base_rate": _q(sum(y) / n),
            "steps": STEPS,
            "step_size": STEP,
            "l2": L2,
            "initial": "zero",
            "penalize_intercept": False,
            "initial_log_loss": _q(math.log(2.0)),
            "final_log_loss": _q(
                _mean(
                    [
                        _loss(_probability(w, xx), yy)
                        for xx, yy in zip(x, y, strict=True)
                    ]
                )
            ),
        },
    }


def _predict_row(model, row):
    if row[2] != "ok":
        return None
    x = _design(_features(row[3:]), model["center"], model["scale"])
    return _q(_probability([model["intercept"], *model["weights"]], x))


def _auc(pairs):
    """Mann-Whitney AUC, giving half credit to tied scores."""
    wins = positives = negatives = 0
    for _, group in groupby(sorted(pairs), key=lambda pair: pair[0]):
        rows = list(group)
        npos = sum(y for _, y in rows)
        nneg = len(rows) - npos
        wins += npos * (negatives + 0.5 * nneg)
        positives += npos
        negatives += nneg
    return _q(wins / (positives * negatives)) if positives and negatives else None


def _scores(pairs):
    n = len(pairs)
    _check(n > 0, "empty sample")
    mistakes = sum((p >= 0.5) != y for p, y in pairs)
    return {
        "n": n,
        "error_count": mistakes,
        "error_rate": _q(mistakes / n),
        "brier": _q(_mean([(p - y) ** 2 for p, y in pairs])),
        "log_loss": _q(_mean([_loss(p, y) for p, y in pairs])),
        "auc": _auc(pairs),
        "predicted_up": sum(p >= 0.5 for p, y in pairs),
        "mean_probability": _q(_mean([p for p, y in pairs])),
    }


def _score(model, inputs, targets):
    # Calculate every prediction before examining availability or values of labels.
    forecasts = [_predict_row(model, a) for a in inputs["rows"]]
    _check(inputs["part"] == targets["part"], "wrong labels")
    records = []
    ignored = Counter()
    for a, b, p in zip(inputs["rows"], targets["rows"], forecasts, strict=True):
        _check(a[:2] == b[:2], "label alignment")
        if a[2] != "ok" or b[2] != "ok":
            ignored[a[2] if a[2] != "ok" else b[2]] += 1
        else:
            records.append((a[1], p, int(b[4] > b[3]), int(b[3] == b[4])))
    baseline = model["fit"]["base_rate"]
    scores = _scores([(p, y) for _, p, y, _ in records])
    base = _scores([(baseline, y) for _, p, y, _ in records])
    blocks = {}
    calibration = []
    for t, p, y, _ in records:
        k = (t - inputs["first"]) // (5 * DAY)
        blocks.setdefault(k, []).append((p - y) ** 2 - (baseline - y) ** 2)
    leaves = (
        [
            _q(_mean([x for k, values in blocks.items() if k != skip for x in values]))
            for skip in sorted(blocks)
        ]
        if len(blocks) > 1
        else []
    )
    for i in range(5):
        items = [(p, y) for _, p, y, _ in records if min(4, int(p * 5)) == i]
        calibration.append(
            {
                "bin": i,
                "n": len(items),
                "mean": _q(_mean([p for p, y in items])),
                "frequency": _q(_mean([y for p, y in items])),
            }
        )
    return {
        "part": inputs["part"],
        "planned": len(forecasts),
        "forecasts": sum(p is not None for p in forecasts),
        "eligible": len(records),
        "excluded": dict(sorted(ignored.items())),
        "positive": sum(r[2] for r in records),
        "ties": sum(r[3] for r in records),
        "candidate": scores,
        "training_rate": base,
        "brier_diff": _q(scores["brier"] - base["brier"]),
        "calibration": calibration,
        "blocks": [
            {"index": k, "n": len(v), "brier_diff": _q(_mean(v))}
            for k, v in sorted(blocks.items())
        ],
        "omit_block_min": min(leaves, default=None),
        "omit_block_max": max(leaves, default=None),
    }
