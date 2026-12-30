"""独立发行协议的离线兼容性检查。输入是各原生读取器核实后的投影，不能签发或执行。"""

import re
from dataclasses import dataclass

from autosali.settings import Rejected
from autosali.strategies.contract import encode, semver
from autosali.strategies.intent import Policy
from autosali.updates import data_model
from autosali.updates.payload import decode, fields, require, sha, trusted
from autosali.updates.targets import DYNAMIC, READERS, renewal_contract

from . import parallel_evidence
from .contracts import ABI, INTENT, LIST, OPEN, OUTPUTS, PREDICTION, Grid, period, symbols, validity
from .forecast_group import HORIZONS, REVIEW
from .market_input import BATCH, GRID, MAX_BARS, negotiate
from .market_input import encode as input_bytes
from .prediction import Specification

PROTOCOL = "1.0.0"
SCHEMA = "autosali.compatibility.v1"
KINDS = ("host", "model", "weights", "strategy")
GROUP_INPUT = "autosali.group-input.v1"
PAIR_NET = "execution:pair-net.v1"
CONTINUOUS = "continuous"
DEMO = "okx-demo"
DEMO_ISSUANCE = "issuance:okx-demo.v1"
_CUTOFFS = ("trainEndMs", "calibrationEndMs", "evaluationEndMs")
COMPONENT_INPUT = "provmo.component-head.v1"
LEGACY_INPUT = "provmo.bcd.ohlcv61.v1"
CORE_OUTPUTS = (*OUTPUTS, "decisionScore")
ID = r"[a-z][a-z0-9-]{0,39}"
CAP = r"[a-z][a-z0-9.-]{0,38}:[a-zA-Z0-9.@_-]{1,96}"
PIN = r"[a-f0-9]{64}"


def _matches(value, pattern):
    require(type(value) is str and re.fullmatch(pattern, value), "标识、能力名或摘要格式不符")


def _list(values, pattern, *, empty=False):
    require(type(values) is list and (0 if empty else 1) <= len(values) <= 64, "能力列表缺少或超限")
    for item in values:
        _matches(item, pattern)
    require(len(set(values)) == len(values), "声明有重复项")


def _within(version, lo, hi):
    return semver(lo) <= semver(version) < semver(hi)


def _stamp(data):
    validity(data["validFromMs"], data["validUntilMs"])
    return data["validFromMs"], data["validUntilMs"]


def _host(spec):
    fields(spec, "provides", "horizons", "maxMinutes", "maxPositions")
    _list(spec["provides"], CAP)
    hs = spec["horizons"]
    require(
        type(hs) is list and 1 <= len(hs) <= 8 and len({period(h) for h in hs}) == len(hs),
        "宿主时效不兼容",
    )
    require(
        type(spec["maxMinutes"]) is type(spec["maxPositions"]) is int
        and 1 <= spec["maxMinutes"] <= MAX_BARS
        and 1 <= spec["maxPositions"] <= 5,
        "宿主行情或席位边界异常",
    )


def _demo_use(entry):
    return (
        entry["scope"] == DEMO
        and DEMO_ISSUANCE in entry["requires"]
        and "x-fixture" not in entry["extensions"]
    )


def _model(entry):
    spec, pin = entry["spec"], entry["artifactSha256"]
    fields(
        spec,
        "runtime",
        "sourceChannel",
        "scoreSemantics",
        "input",
        "output",
        "fields",
        "layoutSha256",
        "horizonSeconds",
        "lastOffsetMs",
        "universe",
        "native",
        "extrapolated",
        "validFromMs",
        "validUntilMs",
    )
    _stamp(spec)
    _matches(spec["layoutSha256"], PIN)
    _matches(spec["runtime"], r"[a-z][a-z0-9.-]{0,37}\.v[1-9][0-9]?")
    g = Grid(spec["horizonSeconds"], spec["lastOffsetMs"])
    require(g.last_offset_ms % g.step == 0, "模型日历末格未对齐")
    require(
        spec["output"] == PREDICTION and spec["fields"] == list(CORE_OUTPUTS),
        "预测字段、概率或收益单位契约不符",
    )
    require(spec["scoreSemantics"] in ("continuous.v1", "class-only.v1"), "方向分性质不明")
    native = symbols(spec["native"])
    extra = symbols(spec["extrapolated"], required=False)
    symbols(native + extra)
    require(
        spec["universe"] in (OPEN, LIST) and (spec["universe"] != OPEN or not extra),
        "模型候选域冲突",
    )
    doc = spec["input"]
    require(
        type(doc) is dict and type(spec["native"]) is type(spec["extrapolated"]) is list,
        "输入结构或目标范围格式不符",
    )
    if doc.get("schema") == COMPONENT_INPUT:
        fields(doc, "schema", "minutes", "inputs", "barSeconds")
        require(
            entry["scope"] == "offline"
            and spec["sourceChannel"] == "components-v1"
            and spec["scoreSemantics"] == "class-only.v1"
            and g.last_offset_ms == (86_400_000 - 1) // g.step * g.step,
            "通用组件只核准原离线用途和日历",
        )
        # 同时复用实际安装的 1.2 读取器校验特征、窗口和算子。
        Specification.parse(
            {
                **{k: entry[k] for k in ("id", "version", "minProtocol", "beforeProtocol")},
                **{
                    k: spec[k]
                    for k in (
                        "runtime",
                        "native",
                        "extrapolated",
                        "universe",
                        "validFromMs",
                        "validUntilMs",
                    )
                },
                "schema": PREDICTION,
                "purpose": "offline",
                "defaultHorizonSeconds": g.seconds,
                "heads": [
                    {
                        "barSeconds": doc["barSeconds"],
                        "horizonSeconds": g.seconds,
                        "lookback": doc["minutes"],
                        "inputs": doc["inputs"],
                        "outputs": list(OUTPUTS),
                    }
                ],
            }
        )
    elif doc.get("schema") == GROUP_INPUT:
        fields(doc, "schema", "minutes", "priorMinutes", "horizonsSeconds", "planSha256")
        _matches(doc["planSha256"], PIN)
        require(
            (entry["scope"] == "offline" or _demo_use(entry))
            and g == REVIEW
            and spec["universe"] == OPEN
            and spec["sourceChannel"] == "separate-v1"
            and spec["scoreSemantics"] == "class-only.v1"
            and spec["runtime"] not in (*READERS, data_model.RUNTIME, data_model.STANDARDIZED)
            and input_bytes(doc["horizonsSeconds"]) == input_bytes(HORIZONS)
            and type(doc["minutes"]) is type(doc["priorMinutes"]) is int
            and 1 <= doc["minutes"] <= doc["minutes"] + doc["priorMinutes"] <= MAX_BARS,
            "多期限输入须核对独立发行通道、用途和输入能力",
        )
    elif doc == {"schema": LEGACY_INPUT, "minutes": 61}:
        require(
            type(doc["minutes"]) is int
            and g == GRID
            and spec["runtime"] == DYNAMIC
            and spec["sourceChannel"] == "simulation-v4-v5"
            and spec["universe"] == OPEN
            and spec["scoreSemantics"] == "continuous.v1",
            "旧输入路由、日历或窗口错误",
        )
    else:
        require(
            spec["runtime"] not in (*READERS, data_model.RUNTIME, data_model.STANDARDIZED)
            and spec["sourceChannel"] == "separate-v1",
            "旧发现通道或运行时不识别新增必需输入",
        )
        request = {"market_input": doc}
        plan = negotiate(request, request, model_sha256=pin)
        require(plan and g == GRID and spec["universe"] == OPEN, "全池输入的时效、日历或范围不符")


def _weights(spec):
    require(type(spec) is dict, "权重声明缺失")
    continuous = spec.get("mode") == CONTINUOUS
    fields(
        spec,
        "modelId",
        "minModel",
        "beforeModel",
        "layoutSha256",
        "inputSha256",
        "coefficientsSha256",
        "renewal",
        "validFromMs",
        "validUntilMs",
        *(("mode", "evidence") if continuous else ()),
    )
    if continuous:
        evidence = spec["evidence"]
        if type(evidence) is dict and evidence.get("schema") in (
            parallel_evidence.SCHEMA,
            parallel_evidence.ARCHIVE,
        ):
            parallel_evidence.declaration(spec)
        else:
            fields(evidence, *_CUTOFFS, "reportSha256", "driftPolicySha256")
            for key in ("reportSha256", "driftPolicySha256"):
                _matches(evidence[key], PIN)
            require(
                spec["validUntilMs"] is None
                and spec["renewal"] is None
                and evidence["reportSha256"] != evidence["driftPolicySha256"]
                and all(type(evidence[k]) is int for k in _CUTOFFS)
                and type(spec["validFromMs"]) is int
                and 10**12 <= evidence["trainEndMs"]
                and evidence["trainEndMs"] + 2 * max(HORIZONS) * 1000
                <= evidence["calibrationEndMs"]
                < evidence["evaluationEndMs"]
                < spec["validFromMs"]
                < 10**13,
                "E_GATE_EVIDENCE 持续权重必须独立评估，禁止续期、伪造终点或倒置截止时钟",
            )
    else:
        _stamp(spec)
    _matches(spec["modelId"], ID)
    for k in ("layoutSha256", "inputSha256", "coefficientsSha256"):
        _matches(spec[k], PIN)
    require(semver(spec["minModel"]) < semver(spec["beforeModel"]), "权重模型范围为空")
    if spec["renewal"] is not None:
        proof = spec["renewal"]
        fields(proof, "index", "manifest")
        renewal_contract(proof["index"])
        renewal_contract(proof["manifest"])


def verify_continuous(weights, report_raw, drift_raw, *, clocks_raw=None):
    """核对外部原件与已审核权重描述。签名、撤销、市场时钟另验。"""
    require(validate(weights)["kind"] == "weights", "E_GATE_EVIDENCE 权重角色错误")
    spec = weights["spec"]
    require(spec.get("mode") == CONTINUOUS, "E_GATE_EVIDENCE 需要持续权重")
    evidence = spec["evidence"]
    parallel = evidence.get("schema") == parallel_evidence.SCHEMA
    for raw, key in ((report_raw, "reportSha256"), (drift_raw, "driftPolicySha256")):
        limit = 65536 if parallel and key == "reportSha256" else 4096
        require(type(raw) is bytes and 0 < len(raw) <= limit, "E_GATE_EVIDENCE 原件超限")
        trusted(raw, evidence[key])
    try:
        report, policy = decode(report_raw), decode(drift_raw)
    except (ValueError, RecursionError):
        raise Rejected("E_GATE_EVIDENCE 报告或策略格式不符") from None
    archive = evidence.get("schema") == parallel_evidence.ARCHIVE
    require(archive or clocks_raw is None, "E_GATE_EVIDENCE 证据模式不符")
    if archive:
        parallel_evidence.verify_archive(weights, report, report_raw, clocks_raw)
    elif parallel:
        parallel_evidence.verify(weights, report, report_raw)
    else:
        fields(
            report,
            "schema",
            "weightSha256",
            "coefficientsSha256",
            "inputSha256",
            *_CUTOFFS,
            "calibrationCount",
            "evaluationCount",
            "brierPpm",
            "tailBreaches",
        )
        require(
            report["schema"] == "autosali.continuous-report.v1"
            and report["weightSha256"] == weights["artifactSha256"]
            and all(report[k] == spec[k] for k in ("coefficientsSha256", "inputSha256"))
            and all(type(report[k]) is int and report[k] == evidence[k] for k in _CUTOFFS)
            and all(
                type(report[k]) is int and 1 <= report[k] < 2**63
                for k in ("calibrationCount", "evaluationCount")
            )
            and type(report["brierPpm"]) is int
            and 0 <= report["brierPpm"] <= 1000000
            and type(report["tailBreaches"]) is int
            and 0 <= report["tailBreaches"] <= report["evaluationCount"]
            and encode(report) == report_raw,
            "E_GATE_EVIDENCE 权重、评估样本数、计量或报告身份不符",
        )
    fields(policy, "schema", "maxDriftBps", "maxRiskBps", "maxAgeMs")
    require(
        policy["schema"] == "autosali.drift-policy.v1"
        and all(
            type(policy[k]) is int and 0 <= policy[k] <= 10000
            for k in ("maxDriftBps", "maxRiskBps")
        )
        and type(policy["maxAgeMs"]) is int
        and 1 <= policy["maxAgeMs"] <= 5000
        and encode(policy) == drift_raw,
        "E_GATE_EVIDENCE 漂移或风险策略缺失、越界",
    )
    return policy


def validate(entry):
    """单件规范化描述。出错即拒绝，扩展仅能携带无语义的显示文本。"""
    fields(
        entry,
        "schema",
        "kind",
        "id",
        "version",
        "revision",
        "artifactSha256",
        "scope",
        "minReleaseProtocol",
        "beforeReleaseProtocol",
        "minProtocol",
        "beforeProtocol",
        "requires",
        "extensions",
        "spec",
    )
    kind = entry["kind"]
    require(
        entry["schema"] == SCHEMA and kind in KINDS and entry["scope"] in ("okx-demo", "offline"),
        "发行协议、角色或用途不支持",
    )
    _matches(entry["id"], ID)
    semver(entry["version"])
    _matches(entry["artifactSha256"], PIN)
    r = entry["revision"]
    require(
        type(r) is int and (1 <= r <= 999999999 if kind == "weights" else r == 0), "发行修订无效"
    )
    require(
        _within(PROTOCOL, entry["minReleaseProtocol"], entry["beforeReleaseProtocol"])
        and _within(ABI, entry["minProtocol"], entry["beforeProtocol"]),
        "发行协议或预测协议不在适用范围",
    )
    _list(entry["requires"], CAP, empty=True)
    extra = entry["extensions"]
    require(type(extra) is dict and len(extra) <= 8, "可选说明超限")
    for name, text in extra.items():
        _matches(name, r"x-[a-z][a-z0-9.-]{0,47}")
        require(
            type(text) is str and len(text) <= 128 and text.isprintable(), "可选说明必须是短文本"
        )
    spec = entry["spec"]
    if kind == "host":
        require(not entry["requires"], "宿主不得依赖外来能力")
        _host(spec)
    elif kind == "model":
        _model(entry)
    elif kind == "weights":
        _weights(spec)
        require(
            spec.get("mode") != CONTINUOUS or entry["scope"] == "offline" or _demo_use(entry),
            "E_GATE_SCOPE 持续权重须明确独立模拟发行能力",
        )
    else:
        rule = Policy.parse(spec)
        require(
            rule.digest == entry["artifactSha256"]
            and all(
                spec[k] == entry[k] for k in ("id", "version", "minProtocol", "beforeProtocol")
            ),
            "策略正文、版本或摘要与发行描述不一致",
        )
    return entry


def _required(model, policy):
    doc = model["input"]
    result = {
        "binding:" + model["runtime"] + "@" + doc["schema"],
        "input:" + doc["schema"],
        "predict:" + PREDICTION,
        "intent:" + INTENT,
        "engine:" + policy["engine"],
        "risk:" + policy["risk"],
        "protection:fixed-bps.v1",
        "universe:" + model["universe"],
    }
    if doc["schema"] == GROUP_INPUT:
        result.update(("transport:group.v1", "funding:independent-calendar.v1"))
    elif doc["schema"] not in (LEGACY_INPUT, COMPONENT_INPUT):
        result.add("transport:" + BATCH)
        result.update("funding:" + r["source"] + ".v1" for r in doc["funding"])
    return result


@dataclass(frozen=True, slots=True)
class Match:
    digests: tuple[str, ...]
    grid: Grid
    first: int
    until: int
    seats: int
    scope: str

    def valid(self, target):
        return self.grid.accepts(target) and self.first <= target < self.until


def group_policy(spec):
    """与 GroupHost 共用同一整组策略入口，禁止选中后才发现缺少成本或复评能力。"""
    policy = Policy.parse(spec)
    require(
        policy.engine == "probability-mean.v1"
        and policy.coverCosts
        and policy.horizonSeconds == REVIEW.seconds
        and policy.rebalanceEvery == 1,
        "E_GROUP_POLICY 整组策略须逐格核对概率、均值和成本",
    )
    return policy


def match(host, model, weights, strategy):
    """仅验证给定版本组合，不寻找替代包，不接受客户端版本号替代能力。"""
    group = (host, model, weights, strategy)
    require(tuple(validate(e)["kind"] for e in group) == KINDS, "发行物角色错位")
    require(all(e["scope"] == host["scope"] for e in group), "禁止混合研究与模拟用途")
    h, m, w, s = (e["spec"] for e in group)
    require(
        s["engine"] != "direction-mean.v1" or m["scoreSemantics"] == "continuous.v1",
        "方向类别不能替代连续方向分",
    )
    need = _required(m, s).union(*(e["requires"] for e in group))
    if w.get("mode") == CONTINUOUS:
        require(m["input"]["schema"] == GROUP_INPUT, "E_GATE_SCOPE 拒绝旧通道持续权重")
        need.add("weights:continuous.v1")
    missing = sorted(need - set(h["provides"]))
    if missing:
        raise Rejected("宿主缺少能力 " + ", ".join(missing))
    doc = m["input"]
    require(doc["minutes"] + doc.get("priorMinutes", 0) <= h["maxMinutes"], "宿主分钟窗口不足")
    if doc["schema"] == GROUP_INPUT:
        if host["scope"] == DEMO:
            require(
                w.get("mode") == CONTINUOUS
                and _demo_use(model)
                and _demo_use(weights)
                and all("x-fixture" not in e["extensions"] for e in group),
                "E_GATE_SCOPE 缺少整组模拟核验能力或混入演示原件",
            )
            group_policy(s)
        require(set(doc["horizonsSeconds"]) <= set(h["horizons"]), "宿主缺少多期限输出")
    require(
        w["modelId"] == model["id"]
        and _within(model["version"], w["minModel"], w["beforeModel"])
        and w["layoutSha256"] == m["layoutSha256"],
        "模型与权重身份、版本或参数布局不兼容",
    )
    # 行情声明使用 market_input 的规范字节，区别于带换行的组件正文。
    require(w["inputSha256"] == sha(input_bytes(m["input"])), "训练与推理输入语义不一致")
    grid = Grid(m["horizonSeconds"], m["lastOffsetMs"])
    require(grid.seconds in s["horizons"] and grid.seconds in h["horizons"], "时效不匹配")
    require(s["universe"] == m["universe"], "策略与模型候选域不一致")
    if s["universe"] == LIST:
        allowed = set(m["native"])
        if s["allowExtrapolation"]:
            allowed.update(m["extrapolated"])
        require(set(s["symbols"]) <= allowed, "策略目标币无模型路由")
    else:
        require(s["allowExtrapolation"], "禁止把原域策略静默扩展为动态外推")
    if w["renewal"] is not None:
        require(
            grid == GRID
            and m["universe"] == OPEN
            and host["scope"] == "okx-demo"
            and m["runtime"] == DYNAMIC
            and "renewal:provmo.weight-renewal.v1" in h["provides"],
            "续期范围或能力错误",
        )
    first = max(e["validFromMs"] for e in (m, w, s))
    until = min(e["validUntilMs"] for e in (m, w, s) if e["validUntilMs"] is not None)
    require(grid.next(first - 1) < until, "模型、权重和策略无共同有效目标")
    return Match(
        tuple(sha(encode(e)) for e in group),
        grid,
        first,
        until,
        min(h["maxPositions"], s["maxPositions"]),
        host["scope"],
    )
