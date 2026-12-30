"""官方模拟数据通道。签名由 GitHub 合入提交提供，逐格风险由本机独立核算。"""

from dataclasses import dataclass
from pathlib import Path

from autosali.strategies.contract import encode, semver
from autosali.updates.payload import decode, fields, read, require, sha, trusted

from .authority import independent_evaluation
from .compatibility import (
    ABI,
    CONTINUOUS,
    CORE_OUTPUTS,
    DEMO,
    DEMO_ISSUANCE,
    OPEN,
    PAIR_NET,
    PREDICTION,
    PROTOCOL,
    group_policy,
    match,
    verify_continuous,
)
from .compatibility import SCHEMA as ENTRY
from .forecast_group import HORIZONS, REVIEW
from .market_input import encode as market_bytes
from .parallel_evidence import ARCHIVE, ARCHIVE_REPORT
from .release_reader import _members

SCHEMA = "autosali.demo-flow.v1"
ROLES = ("model", "weights", "clocks", "evaluation", "report", "drift")
RUNTIME = "provmo-group.v1"
# 受审宿主能力，不能从候选清单复制。长期权重不受自然月末限制。
INPUT = {
    "schema": "autosali.group-input.v1",
    "minutes": 1440,
    "priorMinutes": 1425,
    "horizonsSeconds": list(HORIZONS),
    "planSha256": "64b5e10dfe9eccf05c63f72426c118410255b22ecc6d8f0b10d8ca695a09095a",
}
OPERATORS = {
    "kernel57.py": "acf2ad1f1dd27174ee6e8b523281fdd4f6d02fd442d0a5eb7634b3f2da7f0ebd",
    "marks54.py": "44c3afb24d4cb0b3da54a0b8c023b8bc1a724cad7eb46ced995603dc2296a737",
    "portable54.py": "d02170385affdec035a389d6700f15f3ff4927d3c43a80ab608284740c03ccf3",
}
HOST = {
    "provides": [
        f"binding:{RUNTIME}@{INPUT['schema']}",
        "input:" + INPUT["schema"],
        "predict:" + PREDICTION,
        "intent:autosali.intent.v1",
        "engine:probability-mean.v1",
        "risk:isolated-net-no-add-reduce-only.v1",
        "protection:fixed-bps.v1",
        "universe:" + OPEN,
        "transport:group.v1",
        "funding:independent-calendar.v1",
        "weights:continuous.v1",
        PAIR_NET,
        DEMO_ISSUANCE,
        "source:github-web-flow.v1",
    ],
    "horizons": list(HORIZONS),
    "maxMinutes": 2865,
    "maxPositions": 5,
}


def entry(role, identity, version, pin, spec, requires=(), revision=0):
    return {
        "schema": ENTRY,
        "kind": role,
        "scope": DEMO,
        "id": identity,
        "version": version,
        "artifactSha256": pin,
        "revision": revision,
        "minProtocol": ABI,
        "beforeProtocol": "2.0.0",
        "minReleaseProtocol": PROTOCOL,
        "beforeReleaseProtocol": "2.0.0",
        "requires": list(requires),
        "extensions": {},
        "spec": spec,
    }


@dataclass(frozen=True)
class Materials:
    digest: str
    entries: tuple
    members: dict
    first_replay_ms: int
    drift: bytes

    @property
    def binding(self):
        return match(*self.entries)

    @property
    def trading_authority(self):
        return False


def contract(strategy):
    return {
        "hostProfileSha256": sha(encode(HOST)),
        "strategySha256": sha(strategy),
        "risk": "independent-96-worst-case.v1",
        "review": "automatic-evidence.v1",
        "execution": PAIR_NET,
        "abi": ABI,
    }


def inspect(manifest, fetch, *, strategy_raw=None):
    """纯数据审查也可离线执行。此函数单独运行不能确立签名来源。"""
    doc = decode(manifest)
    fields(
        doc, "schema", "scope", "version", "revision", "validFromMs", "files", "history", "revoked"
    )
    require(
        doc["schema"] == SCHEMA
        and doc["scope"] == DEMO
        and encode(doc) == manifest
        and type(doc["history"]) is dict
        and type(doc["revoked"]) is list
        and all(type(x) is str for x in doc["revoked"]),
        "E_FLOW_PROFILE 协议或用途不符",
    )
    version = doc["version"]
    semver(version)
    first = doc["validFromMs"]
    rev = doc["revision"]
    require(type(first) is int and type(rev) is int and 1 <= rev <= 999999999)
    pins = doc["files"]
    fields(pins, *ROLES)
    require(
        len(set(pins.values())) == len(ROLES)
        and not set(doc["revoked"]).intersection(
            [version, sha(manifest), *pins.values(), *OPERATORS.values()]
        ),
        "E_FLOW_REVOKED",
    )
    files = {}
    for name, pin in pins.items():
        raw = fetch(pin)
        require(type(raw) is bytes and 0 < len(raw) <= 2 * 1024**2)
        trusted(raw, pin)
        files[name] = decode(raw)
        require(encode(files[name]) == raw, "原件规范字节不符")
    m, w, c, e, r, d = (files[n] for n in ROLES)
    if strategy_raw is None:
        from autosali.strategies.source import pair_intent

        strategy_raw = pair_intent(m["compatibility"]["strategySha256"])
    s = decode(strategy_raw)
    require(
        encode(s) == strategy_raw and m["compatibility"] == contract(strategy_raw),
        "宿主能力、策略原件或风险模式不符",
    )
    require(not set(doc["revoked"]).intersection([sha(strategy_raw), sha(encode(HOST))]))

    for name, item in (("model", m), ("weights", w)):
        require(
            item["schema"] == SCHEMA
            and item["role"] == name
            and item["scope"] == DEMO
            and item["source"] == "github-web-flow"
            and item["version"] == version
            and type(item["validFromMs"]) is int
            and item["validFromMs"] == first,
            "发行用途、通道或起点不符",
        )
    common = ("schema", "role", "scope", "source", "version", "validFromMs", "originalSha256")
    fields(
        m,
        *common,
        "compatibility",
        "layout",
        "input",
        "implementationSha256",
        "direction",
        "stepSeconds",
    )
    fields(
        w,
        *common,
        "revision",
        "clocksSha256",
        "sourceNominalUtcMs",
        "sourceRevision",
        "sourceSha256",
        "inputSha256",
        "layoutSha256",
        "coefficientsSha256",
        "coefficients",
    )
    require(
        m["implementationSha256"] == OPERATORS
        and encode(m["input"]) == encode(INPUT)
        and m["direction"] == "mean.sign"
        and type(m["stepSeconds"]) is int
        and m["stepSeconds"] == 900
        and type(w["revision"]) is int
        and w["revision"] == rev
        and w["inputSha256"] == sha(market_bytes(INPUT))
        and w["layoutSha256"] == sha(encode(m["layout"]))
        and w["coefficientsSha256"] == sha(encode(w["coefficients"]))
        and w["clocksSha256"] == pins["clocks"]
        and w["sourceSha256"] == c["frozenSourceSha256"],
        "模型算子、输入或权重原文不符",
    )
    # 按冻结原文重新构造历史来源，仅用于逐字节核对，历史件始终保持 offline。
    for item in (m, w):
        original = {
            k: v for k, v in item.items() if k not in (*common, "revision", "compatibility")
        }
        original.update(role=item["role"], scope="offline", signed=False, activation=None)
        if item is m:
            original.update(version=version, sourceChannel="separate-v1", versionedStrategy=False)
        trusted(encode(original), item["originalSha256"])
    require(
        e["sample"]["pins"] == [m["originalSha256"], w["originalSha256"], pins["clocks"]],
        "原始数据与独立样本来源不一致",
    )
    require(r["schema"] == ARCHIVE_REPORT and r["weightSha256"] == pins["weights"])
    members = _members(m["layout"], w["coefficients"], c["memberSha256"])
    ev = {
        "schema": ARCHIVE,
        "reportSha256": pins["report"],
        "clocksSha256": pins["clocks"],
        "memberIndexSha256": sha(encode(c["memberSha256"])),
        "frozenSourceSha256": w["sourceSha256"],
        "driftPolicySha256": pins["drift"],
        "evaluationEndMs": e["evaluation"]["labelsReceivedMs"],
    }
    require(not set(doc["revoked"]).intersection(v for k, v in ev.items() if k.endswith("Sha256")))
    common_spec = {k: w[k] for k in ("inputSha256", "layoutSha256", "coefficientsSha256")}
    model_id = "provmo-group"
    weight = entry(
        "weights",
        "provmo-group-weights",
        version,
        pins["weights"],
        {
            "modelId": model_id,
            "minModel": version,
            "beforeModel": f"{semver(version)[0] + 1}.0.0",
            **common_spec,
            "renewal": None,
            "validFromMs": first,
            "validUntilMs": None,
            "mode": CONTINUOUS,
            "evidence": ev,
        },
        (DEMO_ISSUANCE, "source:github-web-flow.v1"),
        rev,
    )
    require(not independent_evaluation(encode(e), weight, r).intersection(doc["revoked"]))
    verify_continuous(weight, encode(r), encode(d), clocks_raw=encode(c))
    rule = group_policy(s)
    model = entry(
        "model",
        model_id,
        version,
        pins["model"],
        {
            "runtime": RUNTIME,
            "sourceChannel": "separate-v1",
            "scoreSemantics": "class-only.v1",
            "input": INPUT,
            "output": PREDICTION,
            "fields": list(CORE_OUTPUTS),
            "layoutSha256": w["layoutSha256"],
            "horizonSeconds": REVIEW.seconds,
            "lastOffsetMs": REVIEW.last_offset_ms,
            "universe": OPEN,
            "native": ["BTC-USDT-SWAP"],
            "extrapolated": [],
            "validFromMs": first,
            "validUntilMs": 253402300799999,
        },
        (DEMO_ISSUANCE, "source:github-web-flow.v1"),
    )
    strategy = entry("strategy", rule.id, rule.version, sha(strategy_raw), s, (PAIR_NET,))
    host = entry("host", "autosali-flow", PROTOCOL, sha(encode(HOST)), HOST)
    entries = (host, model, weight, strategy)
    binding = match(*entries)
    require(binding.seats <= 5 and binding.grid == REVIEW)
    require(not set(doc["revoked"]).intersection(binding.digests))
    return Materials(sha(manifest), entries, members, c["firstReplayMs"], encode(d))


def operators(kernel):
    """由安装端固定入口。绝不根据数据包中的路径导入代码。"""
    installed = {
        Path(module.__file__).name: sha(read(Path(module.__file__), 256 * 1024))
        for module in (kernel, kernel.p, kernel.marks)
    }
    require(
        installed == OPERATORS and kernel.INPUT == INPUT, "E_FLOW_RUNTIME 本地算子未安装或摘要不符"
    )
    return installed


def load(*, kernel, version=None):
    from .flow_source import source

    operators(kernel)
    origin = source(version)
    result = inspect(origin.manifest, origin.read)
    origin.confirm()
    return result, origin.commit
