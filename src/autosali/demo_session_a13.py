"""本机记录与 ProvMO A13 只读协议的差异，绝不产出 A13 接收文件。

A13 的场所固定为 hyperliquid.native_perp，还要求 D/V、四参照和独立见证。
OKX 记录与旧留出均不具备这些条件。这里仅核对能从原件复核的字段。
保留本地原始精度、币种与事件语义，不用模拟表现填充行情真值。
"""

import hashlib
import json
import re
from datetime import UTC, datetime
from decimal import Decimal

from autosali.demo_experiment import CONTRACT

from .market import DAY, HOUR

TARGET = "provmo-a13-readonly-1"


def digest(obj) -> str:
    """仅对当前明确选取的本机证据计算摘要，不作为 A13 的预测根或见证。"""
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


def _time(ms):
    if type(ms) is not int or not 0 < ms < 253402300800000:
        return None
    instant = datetime.fromtimestamp(ms // 1000, UTC).replace(microsecond=ms % 1000 * 1000)
    return instant.isoformat().replace("+00:00", "Z")


def _decimal(value):
    return isinstance(value, str) and bool(re.fullmatch(r"-?[0-9]{1,12}(?:\.[0-9]{1,12})?", value))


def timing(row, logged_ms):
    """只核对本机时序。无原始记录时钟的旧预测不得凭导出时间补办事前登记。"""
    if (
        row.get("result") == "research_only"
        or row.get("dataSource") == "provmo_holdout24"
        or row.get("predictionKind") == "historical_replay"
        or (row.get("model") in ("ProvMO 0.1", "0.1") and row.get("experimentSha256") != CONTRACT)
    ):
        return "historical_replay"
    if row.get("predictionKind") == "late":
        return "late"
    if row.get("dataSource") not in ("okx_public_history_candles_1H", "fixture"):
        return None
    t, generated = row.get("targetStart"), row.get("generatedAt")
    if row.get("predictionKind") != "prospective" or not all(
        _time(x) for x in (t, generated, logged_ms)
    ):
        return None
    if (
        t <= 26 * HOUR
        or t % DAY
        or row.get("signalAt") != t
        or row.get("targetEnd") != t + DAY
        or row.get("inputStart") != t - 26 * HOUR
        or row.get("inputEnd") != t - 2 * HOUR
    ):
        return None
    if generated >= t or logged_ms >= t:
        return "late"
    if t - HOUR <= generated <= logged_ms and row.get("inputEndExclusive") == t - HOUR:
        return "prospective"
    return None


def check(row: dict, logged_ms: int) -> dict:
    """白名单诊断，不复制标识、请求、原始异常或自由文本。任何输入均不会取得资格。"""
    issues = ["venue", "independent_witness", "source_manifests"]
    info = {
        "target": TARGET,
        "eligible": False,
        "independent": False,
        "loggedUtc": _time(logged_ms),
        "missingOrIncompatible": issues,
    }
    if info["loggedUtc"] is None:
        issues.append("logged_utc")
    if row.get("source") == "fixture" or row.get("dataSource") == "fixture":
        issues.append("fixture")
    kind = row.get("kind")
    if kind == "decision":
        issues.extend(("dual_models_and_references", "training_timeline"))
        if timing(row, logged_ms) != "prospective":
            issues.append("before_target")
        t, inputs = row.get("signalAt"), row.get("inputCloses")
        if (
            not _time(t)
            or t % DAY
            or row.get("inputStart") != t - 26 * HOUR
            or row.get("inputEnd") != t - 2 * HOUR
            or row.get("inputEndExclusive") != t - HOUR
        ):
            issues.append("input_window")
        else:
            info.update(inputStartUtc=_time(t - 26 * HOUR), inputEndUtc=_time(t - HOUR))
        if not (
            isinstance(inputs, list)
            and len(inputs) == 25
            and all(_decimal(v) and Decimal(v) > 0 for v in inputs)
            and digest(inputs) == row.get("inputSha256")
        ):
            issues.append("input_evidence")
        for name in ("modelSha256", "modelDigest"):
            value = row.get(name)
            if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
                issues.append(name)
        p = row.get("probabilityUp")
        if not _decimal(p) or not 0 <= Decimal(p) <= 1:
            issues.append("p")
    elif kind in ("order", "fill"):
        # 本机意图不能推定已提交。不可用累计量或持仓快照推算单笔成交前后仓位。
        issues.extend(("paper_event_chain", "unit_dictionary", "position_before_after"))
    elif kind == "direction_24h":
        # 本地标签只有确认小时线与采集时刻。没有独立定版、核验、成熟时钟或 V 真值。
        issues.extend(("independent_truth_clocks", "mark_closes24"))
    else:
        issues.append("kind")
    return info
