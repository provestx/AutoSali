"""显式读取 ProvMO 独立模拟目录。只返回已核对的原文，不安装、不执行，亦不替换 r4。"""

import re
import subprocess
import sys
from dataclasses import dataclass, field

from autosali.settings import Rejected
from autosali.strategies.contract import encode, semver
from autosali.updates import github_cli
from autosali.updates.delivery import CHANGED, verified_commit
from autosali.updates.model_source import API, JSON, NO_CLI, RAW, REPO, SOURCE, ModelSource
from autosali.updates.payload import decode, fields, require, sha, trusted
from autosali.updates.reads import ReadBudget, command_failure

from .demo_flow import DEMO, OPERATORS, ROLES, SCHEMA

_LABEL = "AutoSali-Demo-SHA256"
_MANIFEST = "manifest.json"
_LIMIT = 512 * 1024
_SHA = re.compile("[a-f0-9]{64}")
_COMMIT = re.compile("[a-f0-9]{40}")
_REVOKED = "当前模拟清单已撤销该版本、提交或原件"


class _CliSource(ModelSource):
    """非 Mac 使用原有受信 gh 路径。令牌留在 gh 内，只允许固定 GitHub API 的 GET。"""

    def __init__(self):
        self.reads = ReadBudget()
        self._gh = github_cli.executable()
        require(self._gh, NO_CLI)

    def _read(self, host, path, accept, limit, *, asset=False, optional=False):
        require(
            host == API
            and accept in (JSON, RAW)
            and not asset
            and not optional
            and (path == "" or path.startswith("/")),
            SOURCE,
        )

        def get(timeout):
            try:
                result = subprocess.run(
                    [
                        self._gh,
                        "api",
                        "--hostname",
                        "github.com",
                        "--method",
                        "GET",
                        "-H",
                        "Accept: " + accept,
                        "repos/" + REPO + path,
                    ],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    cwd="/",
                    env=github_cli.environment(),
                    timeout=timeout,
                    check=True,
                )
            except subprocess.CalledProcessError as exc:
                command_failure(exc)
            require(0 < len(result.stdout) <= limit, SOURCE)
            return result.stdout

        return self.reads.read(get)


def _transport():
    return ModelSource() if sys.platform == "darwin" else _CliSource()


def _signed(record):
    commit, tree = verified_commit(record)
    message = record["commit"].get("message")
    require(type(message) is str, SOURCE)
    lines = re.findall(rf"^{_LABEL}: ([a-f0-9]{{64}})$", message, re.MULTILINE)
    require(message.count(_LABEL) == len(lines) == 1, "签名提交缺少唯一模拟清单摘要")
    return commit, tree, lines[0]


def _head(client):
    require(client.identity() is True, SOURCE)
    return _signed(client.main())


def _validate(raw):
    try:
        data = decode(raw)
        fields(
            data,
            "schema",
            "scope",
            "version",
            "history",
            "revoked",
            "files",
            "revision",
            "validFromMs",
        )
        require(
            encode(data) == raw
            and data["schema"] == SCHEMA
            and data["scope"] == DEMO
            and type(data["revision"]) is int
            and 1 <= data["revision"] <= 999999999
            and type(data["validFromMs"]) is int
            and 0 < data["validFromMs"] < 253402300800000,
            SOURCE,
        )
        version = semver(data["version"])
        files, history, revoked = data["files"], data["history"], data["revoked"]
        fields(files, *ROLES)
        require(
            all(type(pin) is str and _SHA.fullmatch(pin) for pin in files.values())
            and len(set(files.values())) == len(ROLES),
            SOURCE,
        )
        require(
            type(history) is dict
            and type(revoked) is list
            and all(type(value) is str and value and value.isprintable() for value in revoked),
            SOURCE,
        )
        for old, ref in history.items():
            fields(ref, "commit", "manifestSha256")
            require(
                semver(old) < version
                and _COMMIT.fullmatch(ref["commit"])
                and _SHA.fullmatch(ref["manifestSha256"]),
                SOURCE,
            )
        return data
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise Rejected("模拟清单原文、版本或用途不符") from None


def _load(client, head):
    _, root, digest = head
    for part in ("releases", "demo-flow-v1"):
        entry = client._tree(root).get(part, {})
        require(entry.get("mode") == "040000" and entry.get("type") == "tree", SOURCE)
        root = entry["sha"]
    items = client._tree(root)
    require(_MANIFEST in items, SOURCE)
    for name, item in items.items():
        limit = _LIMIT if name == _MANIFEST else 2 * 1024**2
        require(
            (name == _MANIFEST or re.fullmatch(r"[a-f0-9]{64}\.bin", name))
            and item.get("mode") == "100644"
            and item.get("type") == "blob"
            and type(item.get("size")) is int
            and 0 < item["size"] <= limit,
            SOURCE,
        )
    raw = client._blob(items[_MANIFEST])
    trusted(raw, digest)
    data = _validate(raw)
    files = []
    for pin in sorted(set(data["files"].values())):
        item = items.get(pin + ".bin")
        require(item is not None, SOURCE)
        files.append((pin, item["sha"], item["size"]))
    return data, raw, tuple(files)


@dataclass(frozen=True, slots=True)
class FlowSource:
    """commit 对应已选版本。激活前须 confirm，适用窗和权限由消费方另核。"""

    commit: str
    manifest: bytes = field(repr=False)
    current_manifest: bytes = field(repr=False)
    _client: ModelSource = field(repr=False)
    _head: tuple[str, str, str] = field(repr=False)
    _files: tuple[tuple[str, str, int], ...] = field(repr=False)

    def read(self, digest):
        require(type(digest) is str and _SHA.fullmatch(digest), SOURCE)
        for pin, oid, size in self._files:
            if pin == digest:
                raw = self._client._blob({"sha": oid, "size": size})
                trusted(raw, digest)
                return raw
        raise Rejected("请求的原件未列入已签名清单")

    def confirm(self):
        require(_head(self._client) == self._head, CHANGED)


def source(version=None, *, observe=None):
    """默认只取当前签名主线。旧版必须由当前清单显式列出，失败不自动切换。"""
    if version is not None:
        semver(version)
    client = _transport()
    current = selected = _head(client)
    latest, latest_raw, files = _load(client, current)
    if observe is not None:
        observe(latest_raw)
    data, raw = latest, latest_raw
    if version is not None and version != latest["version"]:
        ref = latest["history"].get(version)
        require(ref is not None, "当前清单未授权此历史版本")
        commit = ref["commit"]
        require(
            not set(latest["revoked"]).intersection((version, commit, ref["manifestSha256"])),
            _REVOKED,
        )
        selected = _signed(client._json("/commits/" + commit + "?per_page=1"))
        require(selected[0] == commit and selected[2] == ref["manifestSha256"], SOURCE)
        data, raw, files = _load(client, selected)
        require(data["version"] == version, SOURCE)
    revoked = set(latest["revoked"]).union(data["revoked"])
    require(
        not revoked.intersection(
            (data["version"], selected[0], sha(raw), *data["files"].values(), *OPERATORS.values())
        ),
        _REVOKED,
    )
    return FlowSource(selected[0], raw, latest_raw, client, current, files)
