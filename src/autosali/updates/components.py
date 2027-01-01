"""组件目录协议。发布版本只参与排序，兼容性由读取协议和本机能力决定。"""

import re

from autosali.settings import Rejected
from autosali.strategies.contract import encode, matches, semver

from .payload import decode, fields, require, sha, trusted

INDEX = "autosali.components.v1"
PAIR = "autosali.pair-intent.v1"
PROTOCOL = "1.0.0"
OBSERVATION_PROTOCOL = "1.1.0"
LIMIT = 128 * 1024
MAX_PACKAGE = {"model": 2 * 1024 * 1024, "strategy": 4096}
ROOT = {"model": "releases/components-v1", "strategy": "strategies/components-v1"}
LABEL = {"model": "ProvMO-Models-SHA256", "strategy": "AutoSali-Parameters-SHA256"}
CHANGED = "组件目录回退、版本被替换或确认已过期，请重新检查"
BAD = "组件目录或包格式不符"


def number(value, minimum, maximum):
    require(type(value) is int and minimum <= value <= maximum, "组件数值类型错误或超限")


def pin(message, kind):
    label = LABEL[kind]
    require(type(message) is str, BAD)
    if label not in message:
        return None
    lines = re.findall(rf"^{label}: ([a-f0-9]{{64}})$", message, re.MULTILINE)
    require(len(lines) == 1 and message.count(label) == 1, "签名提交缺少唯一组件目录摘要")
    return lines[0]


def negotiate(manifest, *, reader=PROTOCOL):
    lo, hi = semver(manifest.get("minProtocol")), semver(manifest.get("beforeProtocol"))
    require(lo < hi, "组件协议范围无效")
    require(lo <= semver(reader) < hi, "当前组件协议不在适用范围内")


def validate(kind, manifest):
    from autosali.abi.contracts import INTENT, PREDICTION

    if kind == "strategy" and manifest.get("schema") == PAIR:
        from autosali.abi.compatibility import PAIR_NET, group_policy

        fields(manifest, "schema", "id", "version", "requires", "intent", "intentSha256")
        policy = group_policy(manifest["intent"])
        require(
            manifest["requires"] == [PAIR_NET]
            and policy.id == manifest["id"]
            and policy.version == manifest["version"],
            "配对策略身份或宿主能力不符",
        )
        trusted(encode(manifest["intent"]), manifest["intentSha256"])
        return policy
    if kind == "strategy" and manifest.get("schema") == INTENT:
        from autosali.strategies.intent import Policy

        return Policy.parse(manifest)
    if kind == "model" and manifest.get("schema") == PREDICTION:
        from autosali.abi.prediction import Specification

        return Specification.parse(manifest)
    if kind == "model":
        from .data_model import FLEXIBLE, validate_heads

        flexible = manifest.get("schema") == FLEXIBLE
        negotiate(manifest, reader=OBSERVATION_PROTOCOL if flexible else PROTOCOL)
        if flexible:
            require(
                semver(manifest["minProtocol"]) >= semver(OBSERVATION_PROTOCOL),
                "多周期模型须声明最低协议 1.1.0",
            )
        return validate_heads(manifest)
    from autosali.strategies.parameters import Parameters

    return Parameters.parse(manifest)


def reason(kind, manifest):
    """单个暂不支持的版本仍可列出，不允许用其余字段猜测兼容性。"""
    try:
        if kind == "strategy" and manifest.get("schema") == PAIR:
            return "请从 ProvMO 页面安装此策略，不能用于单币模拟"
        validate(kind, manifest)
    except Rejected as exc:
        return str(exc)
    except (TypeError, KeyError, ValueError, OverflowError):
        return BAD
    return None


def catalog(index, kind):
    fields(index, "schema", "kind", "revision", "entries")
    require(index["schema"] == INDEX and index["kind"] == kind, "组件目录协议或来源不符")
    number(index["revision"], 1, 999999999)
    rows = index["entries"]
    require(type(rows) is list and 0 < len(rows) <= 128 and len(encode(index)) <= LIMIT, BAD)
    seen = set()
    entries = {}
    for row in rows:
        fields(row, "manifest", "digest", "bytes")
        digest, manifest = row["digest"], row["manifest"]
        matches(digest, "[0-9a-f]{64}")
        number(row["bytes"], 1, MAX_PACKAGE[kind])
        require(type(manifest) is dict and len(encode(manifest)) <= 4096, BAD)
        matches(manifest.get("id"), r"[a-z][a-z0-9-]{0,39}")
        key = (manifest["id"], semver(manifest.get("version")))
        require(key not in seen and digest not in entries, "组件版本或摘要重复")
        if kind == "model":
            require(key[0] == "provmo" and key[1] > (0, 2, 0), "与历史模型身份冲突")
        else:
            raw = encode(manifest)
            require(sha(raw) == digest and len(raw) == row["bytes"], BAD)
        seen.add(key)
        entries[digest] = row
    return entries


def advance(old, new, kind):
    current = catalog(new, kind)
    if old is not None:
        require(encode(old) == encode(new) or new["revision"] > old["revision"], CHANGED)
        for digest, row in catalog(old, kind).items():
            require(encode(current.get(digest)) == encode(row), CHANGED)
    return current


def signed_index(raw, digest, kind):
    require(0 < len(raw) <= LIMIT, BAD)
    trusted(raw, digest)
    data = decode(raw)
    require(encode(data) == raw, "组件目录必须使用规范 JSON")
    catalog(data, kind)
    return data


def verify(raw, entry, kind):
    require(0 < len(raw) == entry["bytes"] <= MAX_PACKAGE[kind], BAD)
    trusted(raw, entry["digest"])
    manifest = entry["manifest"]
    spec = validate(kind, manifest)
    obj = decode(raw)
    require(encode(obj) == raw, "组件必须为规范纯数据 JSON")
    if kind == "strategy":
        require(encode(manifest) == raw, CHANGED)
        return spec
    from .data_model import load

    fields(obj, "manifest", "weights", "vectors")
    require(encode(manifest) == encode(obj["manifest"]), CHANGED)
    from autosali.abi import prediction

    if isinstance(spec, prediction.Specification):
        return prediction.load(entry, spec, obj)
    return load(
        entry["digest"],
        manifest["version"],
        spec,
        obj["weights"],
        obj["vectors"],
        manifest.get("defaultHorizonSeconds", 180),
    )
