"""仅在本机检查 3M 反馈格式，离线复算，输出计数。不自动导入、上传或训练。"""

import argparse
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path

from autosali import demo_scan as market
from autosali import demo_three as m
from autosali import demo_three_strategy as policy
from autosali.okx.wire import check_symbol
from autosali.updates.payload import require, sha


def inspect_feedback(file, home):
    model = m.load(home)
    lines = file.read_bytes().splitlines(keepends=True)
    meta = json.loads(lines.pop())
    fixture = meta["source"] == "fixture"
    require(
        meta["kind"] == "manifest"
        and meta["schema"] == "autosali.provmo.v1"
        and meta["source"] in ("okx_demo", "fixture")
        and meta["labelRule"] == "close[t+180s] > close[t]"
        and meta["independent"] is False
        and meta["a13Eligible"] is False
    )
    if not fixture or meta.get("sha256"):
        require(sha(b"".join(lines)) == meta["sha256"])
    rows = list(map(json.loads, lines))
    require(Counter(row["kind"] for row in rows) == meta["counts"])
    count = Counter()
    seen = set()
    frozen = None
    for row in rows:
        require(
            row["sessionId"] == meta["sessionId"]
            and row["independent"] is False
            and row["a13Eligible"] is False
            and row["recordedAt"] <= meta["cutoffUtcMs"]
            and row["source"] in (("fixture",) if fixture else ("local", "okx_demo"))
        )
        if "strategySha256" in row:
            selected = policy.from_fields(row)
            require(frozen is None or frozen == selected)
            frozen = selected
        if row.get("predictionKind") != "three_minute":
            continue
        t = row["targetStart"]
        symbol = row["instId"]
        key = sha(f"{m.PIN}/{symbol}/{t}".encode())
        require(
            check_symbol(symbol) == symbol
            and key == row["forecastKeySha256"]
            and key not in seen
            and row["kind"] == "risk"
            and row["trainingEligible"] is False
            and row["dataSource"] == ("fixture" if fixture else "okx_public_history_candles_1m")
            and (
                row["experimentSha256"] in (policy.V2_CONTRACT, policy.CONTRACT, *policy.CATALOGS)
                or (row["experimentSha256"] == policy.OLD_CONTRACT and symbol in m.SYMBOLS)
            )
            and all(row[k] == v for k, v in m.IDENTITY.items())
        )
        seen.add(key)
        c, v = row["inputCloses"], row["inputVolumes"]
        end = t + m.STEP
        require(
            row["inputSha256"] == m.window_digest(symbol, t, c, v)
            and row["inputStart"] == t - m.BAR * m.COUNT
            and row["inputEndExclusive"] == t
            and end == row["targetEnd"]
            and t
            <= row["assessedAt"]
            <= row["receivedAt"]
            <= row["generatedAt"]
            <= row["recordedAt"]
            < end
        )
        p, r = m.score(model, t, c, v)
        require(
            abs(p - float(row["probabilityUp"])) < 1e-12
            and abs(r - float(row["expectedReturnBps"])) < 1e-12
        )
        if row["experimentSha256"] in (policy.V2_CONTRACT, policy.CONTRACT, *policy.CATALOGS):
            prob, ret = Decimal(row["probabilityUp"]), Decimal(row["expectedReturnBps"])
            actual_side = (
                policy.from_fields(row).compare(prob, ret)[0]
                if row["experimentSha256"] in policy.CATALOGS
                else policy.direction(prob, ret)
            )
            require(
                row["side"] == actual_side
                and row["comparisonSide"] == policy.direction(prob, ret, comparison=True)
            )
            spread = Decimal(row["spreadBps"])
            require(row["modelDomain"] == market.domain(symbol) and 0 <= spread <= 10)
            require(
                all(
                    row[k] == v
                    for k, v in market.shadows(Decimal(row["expectedReturnBps"]), spread).items()
                )
            )
            if row["labelStatus"] == "mature":
                actual = (Decimal(row["targetClose"]) / Decimal(c[-1]) - 1) * 10000
                require(all(row[k] == v for k, v in market.shadows(actual, spread, True).items()))
        status = row["labelStatus"]
        require(status in ("pending", "missing", "mature"))
        if status == "mature":
            require(
                end <= row["availableAt"] <= meta["cutoffUtcMs"]
                and row["labelUp"] is (Decimal(row["targetClose"]) > Decimal(c[-1]))
            )
        else:
            require(row.get("labelUp") is None)
        count[status] += 1
    return {
        "source": meta["source"],
        "forecasts": len(seen),
        "labels": dict(count),
        "fills": meta["counts"].get("fill", 0),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("feedback", type=Path)
    parser.add_argument("model_directory", type=Path)
    opts = parser.parse_args()
    try:
        print(json.dumps(inspect_feedback(opts.feedback, opts.model_directory.resolve())))
    except (ValueError, ArithmeticError, TypeError, LookupError, OSError):
        raise SystemExit("校验失败，未接收数据。") from None
