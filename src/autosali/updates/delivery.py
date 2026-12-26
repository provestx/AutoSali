"""向 GitHub 仓库请求数据。只使用独立的临时裸库，不检出或运行远端代码。"""

import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path

import httpx

from autosali.settings import Rejected

from .archive import RESEARCH_PREFIX, write
from .payload import MAX, PIN, decode, require, safe_name, sha, version

REMOTE = {
    "software": "https://github.com/provestx/AutoSali.git",
    "model": "https://github.com/provestx/ProvMO.git",
}
BRANCH = {"software": "main", "model": "main"}
REPOSITORIES = {"software": "provestx/AutoSali", "model": "provestx/ProvMO"}


def github_main(channel):
    """独立向固定的 GitHub API 核对提交身份，禁止跟随重定向或把凭证交给远端仓库。"""
    endpoint = f"repos/{REPOSITORIES[channel]}/branches/main"
    error = "无法验证 GitHub 发布记录。请检查网络、访问权限或 API 配额，稍后重新检查"
    try:
        with httpx.stream(
            "GET", f"https://api.github.com/{endpoint}", timeout=15, follow_redirects=False
        ) as reply:
            if reply.status_code == 200:
                data = bytearray()
                for block in reply.iter_bytes(16384):
                    data.extend(block)
                    require(len(data) <= 131072, error)
            elif reply.status_code in (403, 404, 429) and shutil.which("gh"):
                # 私有库或匿名额度用尽时，授权由本机 GitHub CLI 管理。禁止交互及输出诊断。
                data = subprocess.run(
                    ["gh", "api", "--hostname", "github.com", endpoint],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    env={**os.environ, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1"},
                    timeout=20,
                    check=True,
                ).stdout
                require(len(data) <= 131072, error)
            else:
                raise Rejected(error)
        return decode(data)["commit"]
    except (httpx.HTTPError, OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        raise Rejected(error) from None


def verify_main(channel, commit, tree):
    record = github_main(channel)
    error = "GitHub 未确认仓库所有者的已签名发布提交，或版本已变化，请稍后重新检查"
    try:
        signed = record["commit"]
        check = signed["verification"]
        require(
            record["sha"] == commit
            and signed["tree"]["sha"] == tree
            and record["author"]["id"] == 306046961  # provestx
            and record["committer"]["id"] == 19864447  # GitHub web-flow
            and check["verified"] is True
            and check["reason"] == "valid",
            error,
        )
    except (TypeError, KeyError):
        raise Rejected(error) from None


def software_index(git, latest, commit):
    """发布者打包后才生成附注标签，避免把包含提交号的 ZIP 摘要写回同一个提交。"""
    tag = f"v{latest}"
    ref = "refs/tags/" + tag
    error = "软件发布摘要缺失或与当前提交不符，请稍后重新检查"
    try:
        git(
            "fetch",
            "--quiet",
            "--no-tags",
            "--depth=1",
            "--filter=blob:none",
            "origin",
            f"{ref}:{ref}",
        )
        require(
            git("cat-file", "-t", ref) == b"tag\n" and int(git("cat-file", "-s", ref)) <= 4096,
            error,
        )
        header, _, body = git("cat-file", "tag", ref).partition(b"\n\n")
        require(header.startswith(f"object {commit}\ntype commit\ntag {tag}\n".encode()), error)
        index = decode(body)
        require(
            isinstance(index, dict)
            and set(index) == {"schema", "version", "commit", "bytes", "sha256"}
            and index["schema"] == "autosali.release.v1"
            and index["version"] == latest
            and index["commit"] == commit
            and type(index["bytes"]) is int
            and 0 < index["bytes"] <= MAX
            and isinstance(index["sha256"], str)
            and re.fullmatch("[0-9a-f]{64}", index["sha256"]),
            error,
        )
        return index
    except (ValueError, TypeError, Rejected):
        raise Rejected(error) from None


def release_index(raw):
    index = decode(raw)
    require(
        isinstance(index, dict)
        and set(index)
        == {"schema", "version", "bytes", "sha256", "manifest_sha256", "model_sha256"}
        and index["schema"] == "provmo.release.v1"
        and type(index["bytes"]) is int
        and 0 < index["bytes"] <= MAX
        and version(index["version"]) >= version("0.1")
        and all(
            isinstance(index[key], str) and re.fullmatch("[0-9a-f]{64}", index[key])
            for key in ("sha256", "manifest_sha256", "model_sha256")
        ),
        "ProvMO 发布索引不兼容",
    )
    return index


def fetch(channel, requested=None):
    """先检查版本。用户明确选择后单独请求该版本，拒绝检查后换包。"""
    require(channel in BRANCH)
    with tempfile.TemporaryDirectory(prefix="autosali-fetch-") as folder:
        root = Path(folder)

        def git(*args):
            # HTTPS 认证交给本机 Git 和已配置的钥匙串助手。绝不接收用户输入的远端或凭证。
            keep = {
                "HOME",
                "USER",
                "LOGNAME",
                "PATH",
                "TMPDIR",
                "LANG",
                "XDG_CONFIG_HOME",
                "HTTPS_PROXY",
                "HTTP_PROXY",
                "NO_PROXY",
                "SSL_CERT_FILE",
                "SSL_CERT_DIR",
            }
            env = {k: v for k, v in os.environ.items() if k.upper() in keep}
            env.update(GIT_TERMINAL_PROMPT="0", GIT_LFS_SKIP_SMUDGE="1", GCM_INTERACTIVE="never")
            try:
                return subprocess.run(
                    [
                        "git",
                        "-c",
                        "core.hooksPath=/dev/null",
                        "-c",
                        "fetch.recurseSubmodules=false",
                        "-c",
                        "http.followRedirects=false",
                        "-c",
                        "http.sslVerify=true",
                        *args,
                    ],
                    cwd=root,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    timeout=90,
                    check=True,
                ).stdout
            except (OSError, subprocess.SubprocessError):
                raise Rejected(
                    "未能读取 "
                    + REMOTE[channel].split("/")[-1].removesuffix(".git")
                    + " GitHub 仓库，请检查网络与 Git HTTPS 授权，或选择本机 ZIP"
                ) from None

        git("init", "--bare", "-q")
        git("remote", "add", "origin", REMOTE[channel])
        options = ["--filter=blob:none"] if channel == "model" or requested is None else []
        git(
            "fetch",
            "--quiet",
            "--no-tags",
            "--depth=1",
            *options,
            "origin",
            "refs/heads/" + BRANCH[channel],
        )
        commit = git("rev-parse", "FETCH_HEAD").decode().strip()
        require(re.fullmatch("[0-9a-f]{40}", commit))
        verify_main(channel, commit, git("rev-parse", f"{commit}^{{tree}}").decode().strip())

        def blob(path, limit):
            # 路径由本机决定，拒绝符号链接、子模块和超限对象。
            row = git("ls-tree", "-z", commit, "--", path)
            require(row.startswith(b"100644 blob ") and row.count(b"\0") == 1)
            target = f"{commit}:{path}"
            size = int(git("cat-file", "-s", target))
            require(0 < size <= limit)
            data = git("cat-file", "blob", target)
            require(len(data) == size)
            return data

        if channel == "model":
            index = release_index(blob("releases/current.json", 4096))
            latest = index["version"]
            require(
                version(latest) != version("0.1") or index["sha256"] == PIN,
                "ProvMO 0.1 与内置摘要不一致",
            )
        else:
            spec = tomllib.loads(blob("pyproject.toml", 128 * 1024).decode())
            require(spec["project"]["name"] == "autosali", "远程产品标识不匹配")
            latest = spec["project"]["version"]
            version(latest)
            require(len(latest.split(".")) == 3, "软件版本格式不兼容")
            index = software_index(git, latest, commit)
        offer = {
            "version": latest,
            "commit": commit,
            "digest": index["sha256"],
            "bytes": index["bytes"],
        }
        if channel == "model":
            offer.update(
                manifestSha256=index["manifest_sha256"],
                modelSha256=index["model_sha256"],
            )
        if requested is None:
            return offer
        require(
            requested == offer and type(requested["bytes"]) is int,
            "远程版本或摘要已变更，请重新检查",
        )
        if channel == "model":
            raw = blob(f"releases/ProvMO-{latest}.zip", offer["bytes"])
            require(
                len(raw) == offer["bytes"] and sha(raw) == offer["digest"],
                "ProvMO 数据包与发布索引不一致",
            )
            return raw

        # 只使用已安装的打包逻辑。远端文件当成字节读取，不导入远程模块。
        items = {}
        total = 0
        # ls-tree 不支持排除路径表达式。先按根目录分流，再对软件检查条目上限。
        rows = [
            row
            for row in git("ls-tree", "-r", "-z", "-l", commit).split(b"\0")[:-1]
            if not row.partition(b"\t")[2].startswith(RESEARCH_PREFIX.encode())
        ]
        require(0 < len(rows) < 1024)
        for row in rows:
            header, path = row.decode().split("\t", 1)
            mode, kind, oid, size = header.split()
            safe_name(path)
            require(
                mode in ("100644", "100755")
                and kind == "blob"
                and path not in ("SOURCE_COMMIT.txt", "SHA256SUMS")
            )
            total += int(size)
            require(total < MAX and int(size) < MAX // 2)
            items[path] = git("cat-file", "blob", oid)
        items["SOURCE_COMMIT.txt"] = (commit + "\n").encode()
        raw = write(root, "AutoSali-" + latest, items).read_bytes()
        require(
            len(raw) == offer["bytes"] and sha(raw) == offer["digest"], "软件包与发布摘要不一致"
        )
        return raw
