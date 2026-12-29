"""仅用固定 GitHub API 读取 ProvMO。登录秘密限于单次更新进程，不交给 Git 或资产主机。"""

import hashlib
import re
import subprocess
import sys
from http.client import HTTPException, HTTPSConnection, IncompleteRead
from urllib.parse import unquote, urlsplit

import httpx

from autosali.settings import Rejected

from . import github_cli
from .payload import decode, require
from .reads import InterruptedRead, ReadBudget, check_status

REPO = "provestx/ProvMO"
API = "api.github.com"
CDN = {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}
SERVICE = "local.autosali.provmo.readonly"
AUTH = "无法读取 ProvMO。请核对专用钥匙串或 Mac 上 gh 的 GitHub 登录和仓库内容只读权限"
NO_CLI = "未找到专用钥匙串条目或安全可执行的 gh，请检查 GitHub CLI 的安装位置、所有者和权限"
SOURCE = "ProvMO 的仓库、签名文件树或发布资产不符，请重新检查"
JSON = "application/vnd.github+json"
RAW = "application/vnd.github.raw+json"


def _secret():
    """只读 Mac 登录钥匙串。仅在专用条目不存在时允许已授权的 gh。"""
    require(sys.platform == "darwin", AUTH)

    def run(*args):
        try:
            return subprocess.run(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd="/",
                env=github_cli.environment(),
                timeout=15,
                check=False,
            )
        except (KeyError, OSError, subprocess.SubprocessError):
            raise Rejected(AUTH) from None

    result = run("/usr/bin/security", "find-generic-password", "-s", SERVICE, "-a", REPO, "-w")
    own = result.returncode != 44  # errSecItemNotFound (-25300)；拒绝访问或超时时不能改用更宽权限
    if not own:
        gh = github_cli.executable()
        require(gh, NO_CLI)
        result = run(gh, "auth", "token", "--hostname", "github.com")
    value = result.stdout.rstrip(b"\r\n")
    require(result.returncode == 0 and re.fullmatch(rb"[A-Za-z0-9_-]{20,512}", value), AUTH)
    require(not own or value.startswith(b"github_pat_"), AUTH)
    return value.decode("ascii")


def _oid(kind, data):
    # 按 Git 对象格式比对已签名根树的引用。发布物另用 SHA-256 校验。
    header = f"{kind} {len(data)}\0".encode()
    return hashlib.sha1(header + data, usedforsecurity=False).hexdigest()


class ModelSource:
    def __init__(self, reads=None):
        self.reads = reads or ReadBudget()
        self._token = _secret()
        self._tls = httpx.create_ssl_context(trust_env=False)

    def _read(self, host, path, accept, limit, *, asset=False, optional=False):
        return self.reads.read(
            lambda timeout: self._request(host, path, accept, limit, asset, optional, timeout)
        )

    def _request(self, host, path, accept, limit, asset, optional, timeout):
        # 每跳独立、无 Cookie、不自动跳转，不在诊断中暴露请求头或带签名的资产地址。
        require(host == API or host in CDN, SOURCE)
        headers = {"Accept": accept, "User-Agent": "AutoSali-ProvMO", "Accept-Encoding": "identity"}
        if host == API:
            require(path == "" or path.startswith("/"), SOURCE)
            path = f"/repos/{REPO}" + path
            headers["Authorization"] = "Bearer " + self._token
            headers["X-GitHub-Api-Version"] = "2022-11-28"
        conn = HTTPSConnection(host, timeout=timeout, context=self._tls)
        try:
            conn.set_debuglevel(0)
            conn.request("GET", path, headers=headers)
            with conn.getresponse() as response:
                check_status(response.status, response.headers)
                if optional and response.status == 404:
                    return None
                if asset and response.status == 302:
                    locations = response.headers.get_all("Location", [])
                    require(len(locations) == 1 and len(locations[0]) <= 8192, SOURCE)
                    location = locations[0]
                    require(
                        location.isascii() and location.isprintable() and "\\" not in location,
                        SOURCE,
                    )
                    url = urlsplit(location)
                    require(
                        url.scheme == "https"
                        and url.netloc in CDN
                        and not url.fragment
                        and url.path.startswith("/")
                        and not url.path.startswith("//"),
                        SOURCE,
                    )
                    target = url.path + ("?" + url.query if url.query else "")
                    require(self._token not in unquote(target), SOURCE)
                    return self._read(url.netloc, target, accept, limit)
                if host == API and response.status in (401, 403, 404):
                    if response.status == 404 and path.startswith(f"/repos/{REPO}/git/"):
                        raise Rejected(SOURCE)
                    raise Rejected(AUTH)
                if host in CDN and response.status in (403, 404):
                    raise Rejected("GitHub 资产链接失效，请重新检查版本")
                require(response.status == 200, SOURCE)
                require(response.getheader("Content-Encoding", "identity") == "identity", SOURCE)
                size = response.getheader("Content-Length")
                require(size is None or (size.isdecimal() and 0 < int(size) <= limit), SOURCE)
                body = bytearray()
                while block := response.read1(min(65536, limit + 1 - len(body))):
                    body.extend(block)
                    require(len(body) <= limit, SOURCE)
                    self.reads.remaining()
                if not body or (size is not None and len(body) < int(size)):
                    raise InterruptedRead
                require(size is None or int(size) == len(body), SOURCE)
                return bytes(body)
        except (Rejected, OSError, IncompleteRead):
            raise
        except (HTTPException, ValueError, OverflowError):
            raise Rejected(SOURCE) from None
        finally:
            conn.close()

    def _json(self, path, *, optional=False):
        raw = self._read(API, path, JSON, 512 * 1024, optional=optional)
        if raw is None and optional:
            return None
        try:
            data = decode(raw)
        except (ValueError, RecursionError):
            raise Rejected(SOURCE) from None
        require(isinstance(data, dict), SOURCE)
        return data

    def identity(self):
        repo = self._json("")
        require(
            type(repo.get("id")) is int
            and repo["id"] == 1512912257
            and repo.get("full_name") == REPO
            and type(repo.get("private")) is bool,
            SOURCE,
        )
        return repo["private"]

    def main(self):
        branch = self._json("/branches/main")
        require(branch.get("name") == "main" and isinstance(branch.get("commit"), dict), SOURCE)
        return branch["commit"]

    def _tree(self, oid):
        require(isinstance(oid, str) and re.fullmatch("[a-f0-9]{40}", oid), SOURCE)
        tree = self._json("/git/trees/" + oid)
        require(
            tree.get("sha") == oid
            and tree.get("truncated") is False
            and isinstance(tree.get("tree"), list),
            SOURCE,
        )
        items, raw = {}, bytearray()
        for item in tree["tree"]:
            require(isinstance(item, dict), SOURCE)
            path, mode, child = item.get("path"), item.get("mode"), item.get("sha")
            require(
                isinstance(path, str)
                and path
                and path not in items
                and path.isprintable()
                and "/" not in path
                and path not in (".", "..")
                and mode in ("040000", "100644", "100755", "120000", "160000")
                and isinstance(child, str)
                and re.fullmatch("[a-f0-9]{40}", child),
                SOURCE,
            )
            raw.extend(f"{mode.lstrip('0')} {path}\0".encode() + bytes.fromhex(child))
            items[path] = item
        require(_oid("tree", raw) == oid, SOURCE)
        return items

    def index(self, root):
        folder = self._tree(root).get("releases", {})
        require(folder.get("type") == "tree" and folder.get("mode") == "040000", SOURCE)
        self._files = self._tree(folder["sha"])
        entry = self._file("current.json", 4096)
        return self._blob(entry)

    def _file(self, name, limit):
        entry = self._files.get(name, {})
        size = entry.get("size")
        require(
            entry.get("mode") == "100644"
            and entry.get("type") == "blob"
            and type(size) is int
            and 0 < size <= limit,
            SOURCE,
        )
        return entry

    def _blob(self, entry):
        raw = self._read(API, "/git/blobs/" + entry["sha"], RAW, entry["size"])
        require(len(raw) == entry["size"] and _oid("blob", raw) == entry["sha"], SOURCE)
        return raw

    def package(self, offer):
        # 正式源始终是签名树中的发布索引。GitHub Release 只能是同一 ZIP 的镜像。
        tag = "v" + offer["version"]
        name = "ProvMO-" + offer["version"] + ".zip"
        entry = self._file(name, offer["bytes"])
        require(entry["size"] == offer["bytes"], SOURCE)
        release = self._json("/releases/tags/" + tag, optional=True)
        if release is None:  # 0.1 只有 releases 目录，无对应 GitHub Release
            return self._blob(entry)
        require(
            release.get("tag_name") == tag
            and release.get("draft") is False
            and release.get("prerelease") is False
            and isinstance(release.get("assets"), list),
            SOURCE,
        )
        matches = [a for a in release["assets"] if isinstance(a, dict) and a.get("name") == name]
        require(len(matches) == 1, SOURCE)
        asset = matches[0]
        asset_id = asset.get("id")
        require(
            type(asset_id) is int
            and asset_id > 0
            and asset.get("state") == "uploaded"
            and type(asset.get("size")) is int
            and asset["size"] == offer["bytes"]
            and asset.get("digest") in (None, "sha256:" + offer["digest"]),
            SOURCE,
        )
        raw = self._read(
            API,
            f"/releases/assets/{asset_id}",
            "application/octet-stream",
            offer["bytes"],
            asset=True,
        )
        require(_oid("blob", raw) == entry["sha"], SOURCE)
        return raw

    def component_catalog(self):
        """沿签名根树逐级验证发布目录。只有历史主线可以没有组件索引。"""
        from . import components
        from .delivery import verified_commit

        require(self.identity() is True, SOURCE)
        record = self.main()
        commit, tree = verified_commit(record)
        pin = components.pin(record["commit"]["message"], "model")
        for part in components.ROOT["model"].split("/"):
            branch = self._tree(tree).get(part)
            if part == "components-v1" and branch is None and pin is None:
                return None
            require(branch and branch["type"] == "tree" and branch["mode"] == "040000", SOURCE)
            tree = branch["sha"]
        require(pin, "签名主线缺少模型目录摘要")
        self._files = self._tree(tree)
        raw = self._blob(self._file("catalog.json", components.LIMIT))
        index = components.signed_index(raw, pin, "model")
        return {"digest": pin, "commit": commit}, index

    def archived_catalog(self, ref):
        """仅从上次已核验的固定提交恢复同摘要的目录，供新旧版本逐项比对。"""
        from . import components

        path = f"/contents/{components.ROOT['model']}/catalog.json?ref={ref['commit']}"
        raw = self._read(API, path, RAW, components.LIMIT)
        return components.signed_index(raw, ref["digest"], "model")

    def component(self, entry):
        blob = self._file(entry["digest"] + ".json", entry["bytes"])
        require(blob["size"] == entry["bytes"], SOURCE)
        return self._blob(blob)
