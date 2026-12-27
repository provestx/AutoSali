"""与 ProvMO A13 对照的本机观测字段。虚拟实验没有独立见证，不构造 A13 登记或真值文件。"""

from datetime import UTC, datetime
from decimal import Decimal

from autosali.demo_experiment import CONTRACT
from autosali.market import DAY, HOUR
from autosali.settings import Rejected

ISSUES = {
    "venue",
    "independent_witness",
    "source_manifests",
    "logged_utc",
    "fixture",
    "dual_models_and_references",
    "training_timeline",
    "before_target",
    "input_window",
    "input_evidence",
    "modelSha256",
    "modelDigest",
    "p",
    "paper_event_chain",
    "unit_dictionary",
    "position_before_after",
}


def issues(row):
    """只转写运行层已知的无资格原因代码。旧账本没有 A13 明细时保持未知。"""
    report = row.get("a13")
    if report is None:
        return None
    if (
        isinstance(report, dict)
        and report.get("target") == "provmo-a13-readonly-1"
        and report.get("eligible") is False
        and report.get("independent") is False
        and isinstance(items := report.get("missingOrIncompatible"), list)
        and all(isinstance(item, str) and item in ISSUES for item in items)
        and {"venue", "independent_witness", "source_manifests"} <= set(items)
    ):
        return sorted(set(items))
    raise Rejected("A13 来源或独立资格记录异常")


def window_end(row):
    """AutoSali 的 inputEnd 是最后一根小时线起点。只有窗口已对齐才能给出右开边界。"""
    target = row.get("signalAt")
    if (
        type(target) is int
        and target > 26 * HOUR
        and target % DAY == 0
        and row.get("targetStart") == target
        and row.get("targetEnd") == target + DAY
        and row.get("inputStart") == target - 26 * HOUR
        and row.get("inputEnd") == target - 2 * HOUR
        and row.get("inputEndExclusive") == target - HOUR
    ):
        return target - HOUR
    return None


def prediction_kind(row, recorded):
    """仅区分本机预测时间。缺少独立见证时，不能将本机提前落账视为 A13 事前登记。"""
    if (
        row.get("result") == "research_only"
        or row.get("predictionKind") == "historical_replay"
        or row.get("dataSource") == "provmo_holdout24"
        or (row.get("model") in ("ProvMO 0.1", "0.1") and row.get("experimentSha256") != CONTRACT)
    ):
        return "historical_replay"
    if row.get("predictionKind") == "late":
        return "late"
    generated = row.get("generatedAt")
    end = window_end(row)
    if (
        row.get("predictionKind") != "prospective"
        or row.get("dataSource") not in ("fixture", "okx_public_history_candles_1H")
        or type(generated) is not int
        or not end
    ):
        return None
    if generated >= row["targetStart"] or recorded >= row["targetStart"]:
        return "late"
    return "prospective" if end <= generated <= recorded else None


def utc(ms):
    if ms is None:
        return None
    return (
        datetime.fromtimestamp(ms // 1000, UTC).strftime("%Y-%m-%dT%H:%M:%S")
        + f".{ms % 1000:03d}000Z"
    )


def observation(event):
    """只对已脱敏的本机列做无损换算。保留原值，未知时不补零，不合成见证、费用或模拟事件。"""
    extra = {"independent": False, "a13Eligible": False}
    if event["kind"] == "market_label":
        # 收齐确认小时线不证明来源已定版、独立方已验收或达到 A13 成熟时点。
        extra.update(finalizedAt=None, verifiedAt=None, matureAt=None)
    else:
        extra["recordedUtc"] = utc(event["recordedAt"])
    if event["kind"] == "decision":
        extra["witnessedAt"] = None
    if event["kind"] == "fill":
        time = event.get("fillTime")
        fee = event.get("fee")
        extra.update(
            fillUtc=utc(time),
            observedDelayMs=event["recordedAt"] - time
            if time and event["recordedAt"] >= time
            else None,
            feeCost=format(Decimal(fee).copy_negate(), "f") if fee is not None else None,
        )
    return {**event, **extra}
