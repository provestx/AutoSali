"""与 ProvMO A13 对照的本机观测字段。无前瞻授权，不构造 forecast、paper_event 或 truth。"""

from datetime import UTC, datetime
from decimal import Decimal

from autosali.market import DAY, HOUR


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
    ):
        return target - HOUR
    return None


def prediction_kind(row, recorded):
    """仅区分本机预测时间。缺少独立见证时，不能将本机提前落账视为 A13 事前登记。"""
    if (
        row.get("result") == "research_only"
        or row.get("predictionKind") == "historical_replay"
        or row.get("dataSource") == "provmo_holdout24"
        or row.get("model") in ("ProvMO 0.1", "0.1")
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
        extra.update(inputEndExclusive=window_end(event), witnessedAt=None)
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
