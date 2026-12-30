"""并行分量的持续权重证据。核对签名所引用的时序及摘要，不替代对原始样本的复算。"""

import re

from autosali.strategies.contract import encode
from autosali.updates.payload import fields, require, sha

from .forecast_group import HORIZONS, REVIEW

SCHEMA = "autosali.parallel-evidence.v1"
ARCHIVE = "autosali.component-evidence.v1"
ARCHIVE_REPORT = "autosali.continuous-report.components.v1"
REPORT = "autosali.continuous-report.parallel.v1"


def _time(value):
    return type(value) is int and 10**12 <= value < 10**13


def _pin(value):
    return type(value) is str and re.fullmatch("[a-f0-9]{64}", value)


def declaration(spec):
    evidence = spec["evidence"]
    archive = evidence.get("schema") == ARCHIVE
    head_keys = (
        ("clocksSha256", "frozenSourceSha256", "memberIndexSha256") if archive else ("headsSha256",)
    )
    pins = (*head_keys, "reportSha256", "driftPolicySha256")
    fields(evidence, "schema", "evaluationEndMs", *pins)
    require(
        evidence["schema"] in (SCHEMA, ARCHIVE)
        and spec["validUntilMs"] is None
        and spec["renewal"] is None
        and all(_pin(evidence[k]) for k in pins)
        and len({evidence[k] for k in pins}) == len(pins)
        and _time(spec["validFromMs"])
        and _time(evidence["evaluationEndMs"])
        and evidence["evaluationEndMs"] < spec["validFromMs"],
        "E_GATE_EVIDENCE 并行分量、评估截止或持续声明无效",
    )


def _window(row, horizon, *, earliest=0, evaluation=False):
    """截止取最后信号的标签末端，实收取全段最迟收齐时间。不得把末端当作到达证明。"""
    clocks = ("firstSignalMs", "lastSignalMs", "labelEndMs", "labelsReceivedMs")
    extra = ("brierPpm", "tailBreaches") if evaluation else ("frozenMs",)
    fields(row, *clocks, "sampleCount", "evidenceSha256", *extra)
    require(
        all(_time(row[k]) for k in clocks)
        and earliest <= row["firstSignalMs"] <= row["lastSignalMs"]
        and row["firstSignalMs"] % REVIEW.step == row["lastSignalMs"] % REVIEW.step == 0
        and row["lastSignalMs"] + horizon == row["labelEndMs"] <= row["labelsReceivedMs"]
        and type(row["sampleCount"]) is int
        and 1 <= row["sampleCount"] < 2**63
        and _pin(row["evidenceSha256"]),
        "E_GATE_EVIDENCE 窗口重叠、标签尚未收齐或缺少样本依据",
    )
    if evaluation:
        require(
            type(row["brierPpm"]) is int
            and 0 <= row["brierPpm"] <= 1000000
            and type(row["tailBreaches"]) is int
            and 0 <= row["tailBreaches"] <= row["sampleCount"],
            "E_GATE_EVIDENCE 评估计量越界",
        )
    else:
        require(
            _time(row["frozenMs"]) and row["labelsReceivedMs"] <= row["frozenMs"],
            "E_GATE_EVIDENCE 参数冻结早于标签实收",
        )


def verify(weights, report, raw):
    spec = weights["spec"]
    evidence = spec["evidence"]
    fields(
        report,
        "schema",
        "weightSha256",
        "coefficientsSha256",
        "inputSha256",
        "driftPolicySha256",
        "heads",
        "fusion",
        "evaluation",
    )
    heads, fusion, evaluation = report["heads"], report["fusion"], report["evaluation"]
    fields(fusion, "headsSha256", "frozenMs", "evidenceSha256")
    require(
        report["schema"] == REPORT
        and report["weightSha256"] == weights["artifactSha256"]
        and all(report[k] == spec[k] for k in ("coefficientsSha256", "inputSha256"))
        and report["driftPolicySha256"] == evidence["driftPolicySha256"]
        and type(heads) is list
        and 1 <= len(heads) <= 64
        and _time(fusion["frozenMs"])
        and _pin(fusion["evidenceSha256"]),
        "E_GATE_EVIDENCE 并行报告、输入、风险规则或融合依据不符",
    )
    names, covered = set(), set()
    earliest = fusion["frozenMs"]
    for head in heads:
        fields(head, "id", "horizonsSeconds", "training", "calibration")
        name, periods = head["id"], head["horizonsSeconds"]
        require(
            type(name) is str
            and re.fullmatch("[A-Za-z0-9][A-Za-z0-9._-]{0,63}", name)
            and name not in names
            and type(periods) is list
            and 1 <= len(periods) <= len(HORIZONS)
            and all(type(h) is int and h in HORIZONS for h in periods)
            and periods == sorted(set(periods)),
            "E_GATE_EVIDENCE 分量标识或标签期限重复、缺失或不支持",
        )
        names.add(name)
        covered.update(periods)
        horizon = max(periods) * 1000
        last = head["training"]
        _window(last, horizon)
        if head["calibration"] is not None:
            # 每头独自等待最长标签成熟、再隔离一期，同时必须实收且已冻结。
            after = max(last["frozenMs"], last["labelEndMs"] + horizon)
            last = head["calibration"]
            _window(last, horizon, earliest=after)
        require(last["frozenMs"] <= fusion["frozenMs"], "E_GATE_EVIDENCE 融合早于分量冻结")
        earliest = max(earliest, last["labelEndMs"] + horizon)
    require(covered == set(HORIZONS), "E_GATE_EVIDENCE 缺少期限证据")
    _window(evaluation, max(HORIZONS) * 1000, earliest=earliest, evaluation=True)
    require(
        evaluation["labelsReceivedMs"] == evidence["evaluationEndMs"]
        and sha(encode(heads)) == fusion["headsSha256"] == evidence["headsSha256"]
        and encode(report) == raw,
        "E_GATE_EVIDENCE 分量清单、评估实收截止或报告原文不符",
    )


def verify_archive(weights, report, raw, clocks_raw):
    """历史重放只证明信息区间。单独绑定评分样本和时间，不把末标签当作实收。"""
    from . import component_clocks

    spec = weights["spec"]
    ev = spec["evidence"]
    fields(
        report,
        "schema",
        "weightSha256",
        "coefficientsSha256",
        "inputSha256",
        "clocksSha256",
        "driftPolicySha256",
        "evaluation",
    )
    require(
        report["schema"] == ARCHIVE_REPORT
        and report["weightSha256"] == weights["artifactSha256"]
        and report["weightSha256"] != ev["frozenSourceSha256"]
        and all(report[k] == spec[k] for k in ("coefficientsSha256", "inputSha256"))
        and all(report[k] == ev[k] for k in ("driftPolicySha256", "clocksSha256"))
        and type(clocks_raw) is bytes
        and 0 < len(clocks_raw) <= 65536
        and encode(report) == raw,
        "E_GATE_EVIDENCE 独立评估、时点原件或参数批次不符",
    )
    clocks = component_clocks.verify(
        clocks_raw,
        digest=ev["clocksSha256"],
        frozen_source_sha256=ev["frozenSourceSha256"],
        member_index_sha256=ev["memberIndexSha256"],
    )
    review = report["evaluation"]
    _window(review, max(HORIZONS) * 1000, earliest=clocks["firstReplayMs"], evaluation=True)
    require(
        review["labelsReceivedMs"] == ev["evaluationEndMs"]
        and review["evidenceSha256"]
        not in (ev["clocksSha256"], ev["frozenSourceSha256"], report["weightSha256"]),
        "E_GATE_EVIDENCE 独立评估实收时点或依据不符",
    )
