"""离线读取器 v1。只接受已校验包中的历史输入，无外部行情或交易接口。"""

import itertools
import math
from datetime import UTC, datetime

from autosali.settings import Rejected

FEATURES = [
    "log_1h",
    "log_6h",
    "log_24h",
    "rms_24h",
    "up_fraction_24h",
    "range_position_24h",
]


def probability(weights, closes):
    changes = [math.log(b / a) for a, b in itertools.pairwise(closes)]
    low, high = min(closes), max(closes)
    features = (
        changes[-1],
        math.log(closes[-1] / closes[-7]),
        math.log(closes[-1] / closes[0]),
        math.sqrt(math.fsum(x * x for x in changes) / 24),
        sum(x > 0 for x in changes) / 24,
        (closes[-1] - low) / (high - low) - 0.5 if high > low else 0.0,
    )
    clip = weights["clip"]
    contributions = [
        w * max(-clip, min(clip, (x - center) / scale))
        for x, w, center, scale in zip(
            features, weights["weights"], weights["center"], weights["scale"], strict=True
        )
    ]
    logit = math.fsum([weights["intercept"], *contributions])
    term = math.exp(-abs(logit))
    return round((1 if logit >= 0 else term) / (1 + term), 12)


def replay(weights, inputs, targets, held, sample=None):
    # 所有概率都在使用标签前独立算出，按冻结精度复算保留期。
    forecasts = [probability(weights, row[3:]) if row[2] == "ok" else None for row in inputs]
    errors, reference = [], []
    selected = None
    for row, p, target in zip(inputs, forecasts, targets, strict=True):
        if p is None or target[2] != "ok":
            continue
        up = target[4] > target[3]
        errors.append((p - up) ** 2)
        reference.append((weights["fit"]["base_rate"] - up) ** 2)
        date = datetime.fromtimestamp(row[1] // 1000, UTC).date().isoformat()
        identifier = row[0] + "@" + date
        if sample == identifier or (
            sample is None and (selected is None or identifier == "BTC-USDT-SWAP@2024-09-01")
        ):
            selected = {"sampleId": identifier, "probability": p, "up": up}
    if selected is None:
        raise Rejected("未找到可评分的保留期样本，请核对合约、日期和数据覆盖")
    n = len(errors)
    brier = round(math.fsum(errors) / n, 12)
    base = round(math.fsum(reference) / n, 12)
    if (
        n != held["usable"]
        or abs(brier - held["brier"]) > 1e-10
        or abs(base - held["reference_brier"]) > 1e-10
    ):
        raise Rejected("离线复算与保留期评分不符，已停止加载")
    return {**selected, "count": n, "brier": brier, "referenceBrier": base}
