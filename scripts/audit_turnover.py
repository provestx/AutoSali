"""离线核对 margin011 已冻结回执。按完整持仓周期计数，部分退出不重复计数。"""

import csv
import gzip
import hashlib
import itertools
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path


def audit(root, key):
    def rows(kind):
        with gzip.open(root / f"{key}-{kind}.csv.gz", "rt") as f:
            yield from csv.DictReader(f)

    metrics = json.loads((root / f"{key}.json").read_text())["metrics"]
    counts = Counter()
    amounts = Counter()
    by_symbol = defaultdict(list)
    opened = {}
    opening_cost = {}
    close_cost = Counter()
    prior = {}
    for r in rows("receipts"):
        qty = int(r["filled_lots"])
        if qty <= 0:
            continue
        action = r["action"]
        amounts[action] += qty * float(r["base_per_lot"]) * float(r["price"])
        symbol = r["symbol"]
        cost = float(r["fee"]) + float(r["slip"])
        if action == "open":
            key_id = symbol, int(r["minute"])
            opened[key_id] = int(r["side"])
            prior[symbol] = key_id
            opening_cost[key_id] = cost
        elif action != "add":
            close_cost[prior[symbol]] += cost
    for p in rows("positions"):
        start, end = int(p["opened"]), int(p["closed"])
        side = opened[p["symbol"], start]
        reason = p["reason"]
        counts[reason] += 1
        counts["cycles"] += 1
        counts["over15"] += end - start > 15
        counts["exact15"] += end - start == 15
        by_symbol[p["symbol"]].append((start, end, side, reason))
    paired_cost = 0.0
    for symbol, periods in by_symbol.items():
        periods.sort()
        for prev, cur in itertools.pairwise(periods):
            gap = cur[0] - prev[1]
            if gap < 0:
                raise ValueError("持仓时间重叠")
            if gap <= 15 and prev[2] == cur[2]:
                counts["same15"] += 1
                paired_cost += close_cost[symbol, prev[0]] + opening_cost[symbol, cur[0]]
                counts["same15_" + prev[3]] += 1
            if gap <= 30 and prev[2] == cur[2]:
                counts["same30"] += 1
    turnover = sum(amounts.values())
    if not (
        len(opened) == counts["cycles"] == metrics["opens"]
        and math.isclose(turnover, metrics["turnover_usdt"], abs_tol=1e-5)
    ):
        raise ValueError("持仓周期或双边成交金额不符")
    return dict(
        window=root.name,
        key=key,
        turnover=turnover / 10000,
        per_cycle=turnover / counts["cycles"],
        margin_pct=metrics["mean_margin_pct"],
        net_pct=metrics["net_pct"],
        adds=metrics["adds"],
        same15_fees_slip=paired_cost,
        **{
            k: counts[k]
            for k in (
                "cycles",
                "guard",
                "backup",
                "risk_cap",
                "review",
                "end",
                "exact15",
                "over15",
                "same15",
                "same30",
                "same15_guard",
                "same15_backup",
                "same15_risk_cap",
                "same15_review",
            )
        },
        **{
            "turn_" + k: amounts[k] / 10000
            for k in ("open", "add", "guard", "backup", "risk_cap", "review", "end")
        },
    )


def report(root, out):
    for line in (root / "checksums").read_text().splitlines():
        digest, name = line.split("  ")
        path = (root / name).resolve()
        if (
            not path.is_relative_to(root.resolve())
            or hashlib.sha256(path.read_bytes()).hexdigest() != digest
        ):
            raise ValueError("历史回执清单不符")
    results = []
    for window in ("main", "late"):
        for suffix in ("", "_stress"):
            base = audit(root / window, "equal4" + suffix)
            for key in (
                "equal4",
                "equal8",
                "equal12",
                "equal20",
                "depth20",
                "equal60",
                "equal80",
                "depth80",
                "slow80",
                "staged80",
            ):
                row = audit(root / window, key + suffix)
                # T=N*A；两种替换顺序取均值，交互项均分。金额含增持和部分成交。
                row["size_delta"] = (
                    (row["per_cycle"] - base["per_cycle"])
                    * (row["cycles"] + base["cycles"])
                    / 20000
                )
                row["count_delta"] = (
                    (row["cycles"] - base["cycles"])
                    * (row["per_cycle"] + base["per_cycle"])
                    / 20000
                )
                if not math.isclose(
                    row["size_delta"] + row["count_delta"],
                    row["turnover"] - base["turnover"],
                    abs_tol=1e-8,
                ):
                    raise ValueError("换手分解不平")
                results.append(row)
    writer = csv.DictWriter(out, fieldnames=list(results[0]))
    writer.writeheader()
    writer.writerows(results)


if __name__ == "__main__":
    report(Path(sys.argv[1]), sys.stdout)
