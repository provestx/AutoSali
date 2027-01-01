"""被动采集 v1。只写公开白名单字段，适用部署与研究时段由独立读端核对。"""

import json
import os
import time
from tempfile import NamedTemporaryFile

from .abi.forecast_group import HORIZONS
from .abi.public_minutes import MINUTE
from .flow_market_tape import folder
from .updates.payload import require


def wire(value):
    return (
        json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()


def publish(root, stamp, value):
    data = wire(value)
    require(len(data) <= 2 * 1024**2, "旁路快照过大")
    path = folder(folder(root / value["kind"]) / str(stamp // 86400000))
    with NamedTemporaryFile(dir=path) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, path / f"{stamp}.json")


def forecast(target, base, inputs):
    cache, _, data, proof, ranks = inputs
    manifest, groups, (now, uncertainty) = base
    require(
        tuple(g.receipt.symbol for g in groups) == ranks and now + uncertainty < target,
        "基座目标或名单无效",
    )
    first, rows = {}, {}
    r = groups[0].receipt
    for group in groups:
        receipt = group.receipt
        require(
            not receipt.synthetic
            and group.spec.source_scope == "okx-demo"
            and receipt.input_sha256 == r.input_sha256
            and receipt.received_ms == r.received_ms
            and receipt.input_received_ms == data["received_ms"]
            and receipt.ready_ms == data["ready_ms"],
            "基座回执无效",
        )
        heads = group.require_current(target_ms=target, now_ms=now, uncertainty_ms=uncertainty)
        require(tuple(h.horizon_seconds for h in heads) == HORIZONS, "期限无效")
        name = receipt.symbol
        rows[name] = [
            [float(h.probability), float(h.mean_bps), float(h.q05_bps), float(h.q95_bps)]
            for h in heads
        ]
        bar = cache[name][target - 2 * MINUTE]
        first[name] = (
            bar.received_ms
            if bar.open_ms not in data.get("restored", {}).get(name, ())
            and bar.received_ms - r.uncertainty_ms >= target - MINUTE
            else None
        )
    return {
        "kind": "forecast",
        "version": 1,
        "synthetic": False,
        "manifest": manifest,
        "target_ms": target,
        "history_start_ms": data["open_ms"][0],
        "input_sha256": r.input_sha256,
        "expected_keys": proof["expected_keys"],
        "expected_history": proof["expected_history"],
        "received_ms": r.input_received_ms,
        "ready_ms": r.ready_ms,
        "issued_ms": r.issued_ms,
        "prediction_ms": r.received_ms,
        "uncertainty_ms": r.uncertainty_ms,
        "first_ms": first,
        "rows": rows,
    }


def minutes(root, bars, restored):
    by_time = {}
    for name, series in bars.items():
        for b in series:
            by_time.setdefault(b.open_ms, {})[name] = [
                float(b.close),
                float(b.contracts),
                None if b.open_ms in restored.get(name, ()) else b.received_ms,
                b.uncertainty_ms,
            ]
    for stamp, rows in sorted(by_time.items()):
        publish(
            root,
            stamp,
            {"kind": "minute", "version": 1, "synthetic": False, "open_ms": stamp, "rows": rows},
        )


def project(root, clock):
    start = time.monotonic_ns()
    server = clock.now()
    margin = clock.anchor.uncertainty + (time.monotonic_ns() - start + 999999) // 1000000
    require(margin <= 1000, "校时误差过大")
    raw = wire({"server_ms": server, "monotonic_ns": start, "uncertainty_ms": margin})
    with NamedTemporaryFile(dir=root, delete=False) as tmp:
        tmp.write(raw)
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(root / "clock-history.jsonl", flags, 0o600), "ab") as log:
            log.write(raw)
        os.replace(tmp.name, root / "clock.json")
    finally:
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)
