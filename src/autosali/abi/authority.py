"""模拟发行通道 v1 的只读验证。首个锚点必须由独立受信配置提供。"""

import re

from autosali.strategies.contract import encode
from autosali.updates.payload import decode, require, sha

from .compatibility import DEMO


def _hex(value, length=64):
    require(
        type(value) is str and len(value) == length and re.fullmatch("[0-9a-f]+", value),
        "标识格式不符",
    )
    return value


def independent_evaluation(raw, weight, report):
    """审核原文、样本与新发行原件逐层绑定。历史归档时间不替代交易所回执时间。"""
    proof = decode(raw)
    require(
        type(proof) is dict
        and encode(proof) == raw
        and proof.get("schema") == "independent-evaluation.v1"
        and proof.get("scope") == DEMO
        and proof.get("purpose") == "retrospective-evaluation-only"
        and proof.get("independentScoring") is True
        and all(
            proof.get(k) is False
            for k in ("releaseAuthorized", "sessionStarted", "tradingAuthority")
        )
        and all(k in proof and proof[k] is None for k in ("issuerAcceptance", "signature")),
        "独立评估原文或用途不符",
    )
    spec = weight["spec"]
    pins = spec["evidence"]
    sample, evaluation = proof["sample"], proof["evaluation"]
    expected = {
        **{k: spec[k] for k in ("coefficientsSha256", "layoutSha256", "inputSha256")},
        **{k: pins[k] for k in ("clocksSha256", "memberIndexSha256", "frozenSourceSha256")},
    }
    require(
        proof["sourceBindings"] == expected
        and report["weightSha256"] == weight["artifactSha256"]
        and encode(evaluation) == encode(report["evaluation"])
        and sha(encode(sample)) == evaluation["evidenceSha256"]
        and sample["releaseAuthorized"] is False
        and sample["live"] is False
        and sample["model"] == _hex(proof["sourceModelCommit"], 40)
        and sample["pins"][-1] == expected["clocksSha256"],
        "独立评估与原件、样本或分量不符",
    )
    ordered = sample["orderedSample"]
    score = sample["result"]["15"]
    metrics = {
        "firstSignalMs": ordered["first"] * 60000,
        "lastSignalMs": ordered["last"] * 60000,
        "labelEndMs": (ordered["last"] + 120) * 60000,
        "labelsReceivedMs": sample["validated_at_D_ms"],
        "sampleCount": ordered["n"],
        "brierPpm": score["brierPpm"],
        "tailBreaches": score["tailBreaches"],
        "evidenceSha256": sha(encode(sample)),
    }
    require(encode(evaluation) == encode(metrics), "评分或时点与样本不符")
    return {
        _hex(proof["pinsSha256"]),
        _hex(proof["sourcePreflightSha256"]),
        evaluation["evidenceSha256"],
        *(_hex(p) for p in sample["pins"]),
    }
