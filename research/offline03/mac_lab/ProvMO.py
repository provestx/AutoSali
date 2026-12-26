"""AutoSali · ProvMO v0.1. Research on frozen historical samples only. Python 3.10+ standard library."""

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


# The release code is the trust anchor. Only the following byte-exact manifests are
# allowed. Editing a downloaded manifest or passing a replacement path cannot add a model.
_TRUSTED = {"0.1": "c084c933e9babfd6ef75e5f5efe58882fcf7a957cd1cc5177d71e7e53c342743"}
_EXPECTED = (
    {
        "model.json",
        "comparison.json",
        "sources.json",
        "fit24.reference.json",
        "fit02.reference.json",
    }
    | {
        part + "." + kind + ".json"
        for part in PARTS
        for kind in ("inputs", "targets", "metrics")
    }
    | {part + ".rules.json" for part in PARTS[1:]}
)


def _unique(pairs):
    obj = {}
    for k, v in pairs:
        _check(k not in obj, "duplicate key")
        obj[k] = v
    return obj


def _reject_number(value):
    raise ValueError("non-finite number")


def _decode(raw):
    obj = json.loads(
        raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_reject_number
    )
    _check(isinstance(obj, dict) and _encode(obj) == raw, "unexpected JSON encoding")
    return obj


def _read_entry(folder, name, digest, expected=None):
    import os
    import stat

    _check(name == "manifest.json" or name in _EXPECTED, "unregistered entry")
    info = os.stat(name, dir_fd=folder, follow_symlinks=False)
    _check(stat.S_ISREG(info.st_mode), "regular file required")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        limit = 65536 if name == "manifest.json" else 2**21
        _check(
            stat.S_ISREG(info.st_mode) and 0 < info.st_size <= limit,
            "type or size rejected",
        )
        _check(expected is None or info.st_size == expected, "length mismatch")
        raw = f.read(limit + 1)
        _check(len(raw) == info.st_size and _sha(raw) == digest, "digest mismatch")
    return raw


def _assert_model(m, manifest):
    _check(
        (m["name"], m["version"], m["kind"], m["purpose"])
        == (NAME, VERSION, "pooled_binary_logistic_l2", "offline_history_only"),
        "unsupported model",
    )
    _check(m["features"] == list(FEATURES) and m["clip"] == CLIP, "feature contract")
    for field in ("weights", "center", "scale"):
        v = m[field]
        _check(
            type(v) is list
            and len(v) == 6
            and all(type(x) in (int, float) and math.isfinite(x) for x in v),
            "invalid coefficients",
        )
    _check(
        min(m["scale"]) >= EPS
        and type(m["intercept"]) in (int, float)
        and math.isfinite(m["intercept"]),
        "numeric range",
    )
    fit = m["fit"]
    _check(
        fit["split"] == "fit24"
        and fit["steps"] == STEPS
        and fit["l2"] == L2
        and fit["step_size"] == STEP,
        "unexpected fit",
    )
    _check(
        manifest["model_sha256"] == manifest["files"]["model.json"]["sha256"],
        "model binding",
    )
    for key, name in (("x_sha256", "inputs"), ("y_sha256", "targets")):
        _check(
            fit[key] == manifest["files"][f"fit24.{name}.json"]["sha256"],
            "training source binding",
        )


def _clock_iso(t):
    from datetime import datetime, timezone

    return (
        datetime.fromtimestamp(t / 1000, timezone.utc)  # noqa: UP017 (Python 3.10)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _assert_panel(panel, part, target, manifest):
    import re

    _check(
        set(panel) == {"part", "first", "stop", "start", "rows"}
        and panel["part"] == part,
        "invalid split schema",
    )
    p = manifest["evaluation"][part]
    first, stop = panel["first"], panel["stop"]
    _check(
        _clock_iso(first) == p["from_utc"]
        and _clock_iso(stop) == p["until_utc"]
        and panel["start"] <= first < stop
        and first % DAY == stop % DAY == 0
        and len(panel["rows"]) == p["planned"],
        "invalid split clock",
    )
    allowed = (
        {"ok", "no_label_volume", "label_gap"}
        if target
        else {"ok", "warmup", "insufficient_train", "feature_gap"}
    )
    prev = {}
    for r in panel["rows"]:
        _check(type(r) is list and len(r) >= 3, "row schema")
        s, t, reason = r[:3]
        _check(
            re.fullmatch(r"[A-Z0-9]{1,32}-USDT-SWAP", s)
            and type(t) is int
            and t == prev.get(s, first - DAY) + DAY
            and t < stop
            and reason in allowed,
            "row calendar",
        )
        prev[s] = t
        if reason == "ok":
            _check(
                len(r) == (5 if target else 28)
                and all(
                    type(x) in (int, float) and 0 < x < 1e30 and math.isfinite(x)
                    for x in r[3:]
                ),
                "sample schema",
            )
            _check(target or t - 26 * HOUR >= panel["start"], "feature before start")
        else:
            _check(len(r) == 3, "unexpected missing payload")
    _check(
        len(prev) == 30 and all(t + DAY == stop for t in prev.values()),
        "incomplete snapshot",
    )


def _load(version, select):
    """No account, package, file-path or URI parameter. Verify every byte before parsing."""
    import os

    _check(type(version) is str and version in _TRUSTED, "untrusted version")
    _check(
        os.name == "posix" and hasattr(os, "O_NOFOLLOW"),
        "local POSIX environment required",
    )
    _check(set(select) <= _EXPECTED, "invalid registry fields")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    root = os.open(os.path.dirname(os.path.abspath(__file__)), flags)
    try:
        registry = os.open("registry", flags, dir_fd=root)
        try:
            fd = os.open(NAME + "-" + version, flags, dir_fd=registry)
            try:
                raw = _read_entry(fd, "manifest.json", _TRUSTED[version])
                meta = _decode(raw)
                _check(
                    (meta["name"], meta["version"], meta["format"], meta["state"])
                    == (NAME, VERSION, 1, "offline_candidate"),
                    "bad manifest header",
                )
                _check(set(meta["files"]) == _EXPECTED, "unknown manifest member")
                # No unlisted file is read or executed, including desktop metadata files.
                pending = {}
                for name in sorted(_EXPECTED):
                    spec = meta["files"][name]
                    item = _read_entry(fd, name, spec["sha256"], spec["bytes"])
                    if name in select or name == "model.json":
                        pending[name] = item
            finally:
                os.close(fd)
        finally:
            os.close(registry)
    finally:
        os.close(root)
    parsed = {name: _decode(raw) for name, raw in pending.items()}
    _assert_model(parsed["model.json"], meta)
    for p in PARTS:
        for kind in ("inputs", "targets"):
            key = f"{p}.{kind}.json"
            if key in parsed:
                _assert_panel(parsed[key], p, kind == "targets", meta)
    return meta, parsed


def registry(version=VERSION):
    """Return the release metadata only if every file matches its pinned fingerprint."""
    meta, _ = _load(version, set())
    return {k: v for k, v in meta.items() if k != "files"}


def _part(part):
    _check(type(part) is str and part in PARTS, "unknown split")
    return part


def predict(part, sample_id, version=VERSION):
    """Retrieve a historical probability without decoding any targets or other periods."""
    part = _part(part)
    key = part + ".inputs.json"
    _, data = _load(version, {key})
    _check(type(sample_id) is str, "historical sample ID required")
    for row in data[key]["rows"]:
        if sample_id == row[0] + "@" + _clock_iso(row[1])[:10]:
            return {
                "name": NAME,
                "version": version,
                "scope": "offline_history_only",
                "part": part,
                "sample_id": sample_id,
                "status": row[2],
                "features_until_utc": _clock_iso(row[1] - HOUR),
                "target_start_utc": _clock_iso(row[1]),
                "target_until_utc": _clock_iso(row[1] + DAY),
                "probability_up_24h": _predict_row(data["model.json"], row),
            }
    raise ValueError("request is outside registered historical samples")


def _equal(a, b):
    if isinstance(a, dict) and isinstance(b, dict):
        return set(a) == set(b) and all(_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b, strict=True))
    if type(a) is float and type(b) is float:
        return math.isclose(a, b, abs_tol=1e-10, rel_tol=0.0)
    return type(a) is type(b) and a == b


def _evaluate(data, part):
    scores = _score(
        data["model.json"], data[part + ".inputs.json"], data[part + ".targets.json"]
    )
    _check(_equal(scores, data[part + ".metrics.json"]), "metrics differ from release")
    return scores


def evaluate(part, version=VERSION):
    """Recompute historical probability errors on a fixed time split."""
    part = _part(part)
    _, data = _load(
        version, {part + "." + k + ".json" for k in ("inputs", "targets", "metrics")}
    )
    return _evaluate(data, part)


def compare(part, version=VERSION):
    """Return estimates for the two reference rules only. There is no model trading P&L."""
    _check(part in PARTS[1:], "evaluation split required")
    _, data = _load(version, {"comparison.json", part + ".rules.json"})
    report = data["comparison.json"]
    _check(
        report["no_model_returns"] is True and report["methods"] == ["sign", "median"],
        "rule semantics",
    )
    return {
        "scope": report["scope"],
        "no_model_returns": True,
        "part": part,
        "methods": report["methods"],
        "difference": report["difference"],
        "reference_classification": data[part + ".rules.json"],
        "paper_comparison": report["phases"][part],
    }


def verify(version=VERSION, refit=False):
    """Read-only integrity, field checks, independent metric replay and optional refit."""
    meta, data = _load(version, _EXPECTED)
    counts = {}
    for part in PARTS:
        result = _evaluate(data, part)
        summary = meta["evaluation"][part]
        _check(
            result["eligible"] == summary["usable"]
            and _equal(result["candidate"]["brier"], summary["brier"]),
            "summary mismatch",
        )
        counts[part] = result["eligible"]
    same = None
    if refit:
        m = _train(data["fit24.inputs.json"], data["fit24.targets.json"])
        _check(_equal(m, data["model.json"]), "refit differs beyond numeric tolerance")
        same = _sha(_encode(m)) == meta["model_sha256"]
    return {
        "name": NAME,
        "version": version,
        "scope": "offline_history_only",
        "verified_files": len(meta["files"]) + 1,
        "model_sha256": meta["model_sha256"],
        "scored_rows": counts,
        "metrics_reproduced": True,
        "refit_checked": bool(refit),
        "refit_byte_identical": same,
    }


def _main():
    import argparse
    import sys

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--version", default=VERSION, help="registered version ID")
    tasks = cli.add_subparsers(dest="command", required=True)
    tasks.add_parser("list", help="read registry metadata")
    tasks.add_parser(
        "verify", help="check files and replay all released scores"
    ).add_argument("--refit", action="store_true")
    for name in ("evaluate", "compare", "predict"):
        parser = tasks.add_parser(name)
        parser.add_argument("part", choices=PARTS[1:] if name == "compare" else PARTS)
        if name == "predict":
            parser.add_argument(
                "sample_id",
                help="registered historical symbol and UTC day, e.g. BTC-USDT-SWAP@2024-09-01",
            )
    opt = cli.parse_args()
    try:
        if opt.command == "list":
            report = registry(opt.version)
        elif opt.command == "verify":
            report = verify(opt.version, opt.refit)
        elif opt.command == "predict":
            report = predict(opt.part, opt.sample_id, opt.version)
        elif opt.command == "compare":
            report = compare(opt.part, opt.version)
        else:
            report = evaluate(opt.part, opt.version)
        print(
            json.dumps(
                report, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False
            )
        )
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        print("Offline verification refused.", str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
