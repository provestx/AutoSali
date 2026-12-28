"""只读同仓库的公开策略分支。GitHub 签名提交的正文独立绑定目录 SHA-256。"""

import re
from time import monotonic

import httpx

from autosali.settings import Rejected
from autosali.updates.delivery import verified_commit
from autosali.updates.payload import decode, require, sha

from .contract import MAX_INDEX, MAX_PACK, catalog, matches, verify_pack
from .portfolio import PACK_V2, PACK_V3, PIN_V2, PIN_V3, ROOT_V2, ROOT_V3, check_v2, check_v3

REPO = "provestx/AutoSali"
BRANCH = "strategy-catalog"
ROOT = "strategies/v1"
HEAD = f"https://api.github.com/repos/{REPO}/branches/{BRANCH}"
ERROR = "GitHub 策略目录不可用，请稍后重新检查"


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


def _base(commit, *, multi=False, five=False):
    matches(commit, "[0-9a-f]{40}")
    return f"https://raw.githubusercontent.com/{REPO}/{commit}/{ROOT_V3 if five else ROOT_V2 if multi else ROOT}"


def check():
    record = decode(_get(HEAD, 131072))
    require(record.get("name") == BRANCH, ERROR)
    commit, _ = verified_commit(record["commit"])
    body = record["commit"]["commit"]["message"]
    pins = re.findall(r"^AutoSali-Strategies-SHA256: ([0-9a-f]{64})$", body, re.MULTILINE)
    require(len(pins) == 1, "策略发布签名中缺少唯一目录摘要")
    multi = PIN_V2 in body
    if multi:
        pins = re.findall(r"^AutoSali-Strategies-V2-SHA256: ([0-9a-f]{64})$", body, re.MULTILINE)
        require(len(pins) == 1 and body.count(PIN_V2) == 1, "组合目录签名缺失或重复")
    five = PIN_V3 in body
    if five:
        pins = re.findall(r"^AutoSali-Strategies-V3-SHA256: ([0-9a-f]{64})$", body, re.MULTILINE)
        require(multi and len(pins) == 1 and body.count(PIN_V3) == 1, "五币目录签名缺失或重复")
    raw = _get(_base(commit, multi=multi, five=five) + "/manifest.json", MAX_INDEX)
    require(sha(raw) == pins[0], "策略目录与签名摘要不一致")
    index = decode(raw)
    (check_v3 if five else check_v2 if multi else catalog)(index)
    return {"commit": commit, "manifest": index}


def download(commit, rule):
    path = f"{rule.id}/{rule.version}.json"
    verify_pack(
        _get(
            f"{_base(commit, multi=rule.schema == PACK_V2, five=rule.schema == PACK_V3)}/{path}",
            MAX_PACK,
        ),
        rule,
    )
