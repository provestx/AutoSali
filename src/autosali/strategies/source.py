"""只读同仓库的公开策略分支。GitHub 签名提交的正文独立绑定目录 SHA-256。"""

import re
import subprocess
from time import monotonic

import httpx

from autosali.settings import Rejected
from autosali.updates import components, github_cli
from autosali.updates.delivery import verified_commit
from autosali.updates.payload import decode, require, sha
from autosali.updates.reads import RATE, ReadError, command_failure

from .contract import MAX_INDEX, MAX_PACK, catalog, matches, verify_content
from .portfolio import (
    ORIGINS,
    PACK_V2,
    PACK_V3,
    PACK_V4,
    PIN_V2,
    PIN_V3,
    PIN_V4,
    ROOT_V2,
    ROOT_V3,
    ROOT_V4,
    check_v2,
    check_v3,
    check_v4,
)

REPO = "provestx/AutoSali"
BRANCH = "strategy-catalog"
ROOT = "strategies/v1"
HEAD = f"https://api.github.com/repos/{REPO}/branches/{BRANCH}"
ERROR = "GitHub 策略目录不可用，请稍后重新检查"


def _authorized_head(limit):
    # Same fixed public branch, same GitHub Verified checks. No token in arguments,
    # no project-controlled executable, and no forwarding to raw asset hosts.
    gh = github_cli.executable()
    if not gh:
        raise ReadError(RATE)
    try:
        result = subprocess.run(
            [gh, "api", "--hostname", "github.com", "--method", "GET",
             "repos/" + REPO + "/branches/" + BRANCH],
            stdin=subprocess.DEVNULL, capture_output=True, cwd="/",
            env=github_cli.environment(), timeout=20, check=True,
        )
    except subprocess.CalledProcessError as exc:
        command_failure(exc)
    except (OSError, subprocess.TimeoutExpired):
        raise ReadError(RATE) from None
    require(0 < len(result.stdout) <= limit, ERROR)
    return result.stdout


def _get(url, limit):
    # 一次请求一个客户端。无会话 Cookie、代理凭据、gh、钥匙串或重定向。
    deadline = monotonic() + 20
    try:
        with httpx.stream(
            "GET",
            url,
            headers={"Accept-Encoding": "identity"},
            timeout=8,
            follow_redirects=False,
            trust_env=False,
        ) as response:
            if url == HEAD and (
                response.status_code == 429
                or (response.status_code == 403
                    and response.headers.get("x-ratelimit-remaining") == "0")
            ):
                return _authorized_head(limit)
            require(response.status_code == 200, ERROR)
            require(response.headers.get("content-encoding", "identity") == "identity", ERROR)
            length = response.headers.get("content-length")
            if length is not None:
                require(length.isdecimal() and 0 < int(length) <= limit, ERROR)
            raw = bytearray()
            for chunk in response.iter_raw():
                raw.extend(chunk)
                require(len(raw) <= limit and monotonic() < deadline, ERROR)
            require(raw and (length is None or int(length) == len(raw)), ERROR)
            return bytes(raw)
    except httpx.HTTPError:
        raise Rejected(ERROR) from None


def _base(commit, *, multi=False, five=False, exits=False):
    matches(commit, "[0-9a-f]{40}")
    root = ROOT_V4 if exits else ROOT_V3 if five else ROOT_V2 if multi else ROOT
    return f"https://raw.githubusercontent.com/{REPO}/{commit}/{root}"


def check():
    record = decode(_get(HEAD, 131072))
    require(record.get("name") == BRANCH, ERROR)
    commit, _ = verified_commit(record["commit"])
    body = record["commit"]["commit"]["message"]
    # 签名必须连续覆盖首版至目标目录，每版只接受一行完整的小写摘要。
    channels = (
        ("AutoSali-Strategies-SHA256", ROOT, catalog),
        (PIN_V2, ROOT_V2, check_v2),
        (PIN_V3, ROOT_V3, check_v3),
        (PIN_V4, ROOT_V4, check_v4),
    )
    last = max((i for i, (label, _, _) in enumerate(channels) if label in body), default=0)
    for label, root, validate in channels[: last + 1]:
        pins = re.findall(rf"^{re.escape(label)}: ([0-9a-f]{{64}})$", body, re.MULTILINE)
        require(len(pins) == 1 and body.count(label) == 1, "策略发布签名中缺少唯一目录摘要")
    raw = _get(f"https://raw.githubusercontent.com/{REPO}/{commit}/{root}/manifest.json", MAX_INDEX)
    require(sha(raw) == pins[0], "策略目录与签名摘要不一致")
    index = decode(raw)
    validate(index)
    release = {"commit": commit, "manifest": index}
    if digest := components.pin(body, "strategy"):
        require(last == len(channels) - 1, "策略发布须保留完整历史目录")
        data = _get(_component_url(commit, "catalog"), components.LIMIT)
        release["components"] = {
            "digest": digest,
            "index": components.signed_index(data, digest, "strategy"),
        }
    return release


def _component_url(commit, name):
    matches(commit, "[0-9a-f]{40}")
    matches(name, "catalog|[0-9a-f]{64}")
    root = components.ROOT["strategy"]
    return f"https://raw.githubusercontent.com/{REPO}/{commit}/{root}/{name}.json"


def download(commit, rule):
    require(rule.compatible, "此策略不适用于当前软件")
    from .intent import Policy
    from .parameters import Parameters

    if type(rule) in (Parameters, Policy):
        entry = {
            "manifest": rule.entry()["rule"],
            "digest": rule.digest,
            "bytes": rule.entry()["bytes"],
        }
        raw = _get(_component_url(commit, rule.digest), entry["bytes"])
        require(components.verify(raw, entry, "strategy") == rule, ERROR)
        return
    # 只读与预登记规则逐项对应的签名源包，不能用新版编号拼接远端路径。
    origin = ORIGINS.get(rule.digest, rule)
    base = _base(
        commit,
        multi=origin.schema == PACK_V2,
        five=origin.schema == PACK_V3,
        exits=origin.schema == PACK_V4,
    )
    verify_content(_get(f"{base}/{origin.id}/{origin.version}.json", MAX_PACK), origin)


def pair_intent(pin):
    """只查当前已签配对类型，不允许把单币意图或同名别版作为回退。"""
    from .contract import encode

    matches(pin, "[0-9a-f]{64}")
    current = check()
    require("components" in current, ERROR)
    rows = components.catalog(current["components"]["index"], "strategy")
    options = [
        row
        for row in rows.values()
        if row["manifest"].get("schema") == components.PAIR
        and row["manifest"].get("intentSha256") == pin
    ]
    require(len(options) == 1, "签名策略目录缺少匹配的配对策略")
    entry = options[0]
    raw = _get(_component_url(current["commit"], entry["digest"]), entry["bytes"])
    components.verify(raw, entry, "strategy")
    return encode(entry["manifest"]["intent"])
