"""向 GitHub 仓库请求数据。仅用临时裸库或受限只读 API，不检出或运行远端代码。"""

import os
import re
import subprocess
import tempfile
from pathlib import Path

import httpx

from autosali.settings import Rejected

from . import github_cli
from .archive import package
from .incremental import SOURCE, SoftwarePlan, read_objects, software_tree, software_version
from .model_source import REPO, ModelSource
from .payload import MAX, PIN, decode, model, require, sha, version
from .reads import (
    CHANGED,
    InterruptedRead,
    PartialUnsupported,
    ReadBudget,
    ReadError,
    check_status,
    command_failure,
)

REMOTE = {
    "software": "https://github.com/provestx/AutoSali.git",
    "model": "https://github.com/provestx/ProvMO.git",
}
BRANCH = {"software": "main", "model": "main"}
REPOSITORIES = {"software": "provestx/AutoSali", "model": REPO}
SIGNATURE = "GitHub 未确认仓库所有者的有效签名，已停止更新"


class AccessRequired(Rejected):
    """匿名检查被拒，允许使用独立的模型读取通道。"""


def github_main(channel, reads=None):
    """独立向固定 GitHub API 确认身份。传输中断不得误判为认证挑战。"""
    reads = reads or ReadBudget()
    endpoint = f"repos/{REPOSITORIES[channel]}/branches/main"
    error = "GitHub 发布记录格式不符，请重新检查"
    gh = None

    def anonymous(timeout):
        nonlocal gh
        with httpx.stream(
            "GET", f"https://api.github.com/{endpoint}", timeout=timeout, follow_redirects=False
        ) as reply:
            if channel == "software":
                check_status(reply.status_code, reply.headers)
            if reply.status_code in (401, 403, 404, 429) and "retry-after" not in reply.headers:
                if channel == "model":
                    raise AccessRequired("ProvMO 需要本机授权")
                gh = github_cli.executable()
                if gh:
                    return None
                raise ReadError(
                    "GitHub API 无权核对软件签名，请检查已登录的 GitHub CLI 及仓库读取授权"
                )
            if channel == "model":
                check_status(reply.status_code, reply.headers)
            require(reply.status_code == 200, error)
            data = bytearray()
            for block in reply.iter_bytes(16384):
                data.extend(block)
                require(len(data) <= 131072, error)
                reads.remaining()
            if not data:
                raise InterruptedRead
            return data

    def cli(timeout):
        try:
            return subprocess.run(
                [gh, "api", "--hostname", "github.com", endpoint],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                cwd="/",
                env=github_cli.environment(),
                timeout=timeout,
                check=True,
            ).stdout
        except subprocess.CalledProcessError as exc:
            command_failure(exc)

    data = reads.read(anonymous)
    if data is None:
        data = reads.read(cli, timeout=20)
    require(0 < len(data) <= 131072, error)
    try:
        return decode(data)["commit"]
    except (ValueError, KeyError, TypeError, RecursionError):
        raise Rejected(error) from None


def verified_commit(record):
    try:
        signed = record["commit"]
        check = signed["verification"]
        commit, tree = record["sha"], signed["tree"]["sha"]
        require(
            re.fullmatch("[0-9a-f]{40}", commit)
            and re.fullmatch("[0-9a-f]{40}", tree)
            and type(record["author"]["id"]) is int
            and record["author"]["id"] == 306046961  # provestx
            and type(record["committer"]["id"]) is int
            and record["committer"]["id"] == 19864447  # GitHub web-flow
            and check["verified"] is True
            and check["reason"] == "valid",
            SIGNATURE,
        )
        return commit, tree
    except (TypeError, KeyError):
        raise Rejected(SIGNATURE) from None


def verify_main(channel, commit, tree, reads=None):
    require(
        verified_commit(github_main(channel, reads)) == (commit, tree),
        "签名提交与 Git 不一致，" + CHANGED,
    )


def software_index(git, latest, commit, *, fetched=False, partial=True):
    """发布者打包后才生成附注标签，避免把包含提交号的 ZIP 摘要写回同一个提交。"""
    tag = f"v{latest}"
    ref = "refs/tags/" + tag
    error = "软件发布摘要缺失或与当前提交不符，请稍后重新检查"
    try:
        if not fetched:
            git(
                "fetch",
                "--quiet",
                "--no-tags",
                "--depth=1",
                *(["--filter=blob:none"] if partial else []),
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
    except ReadError:
        raise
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


def _model_offer(commit, raw):
    index = release_index(raw)
    require(
        version(index["version"]) != version("0.1") or index["sha256"] == PIN,
        "ProvMO 0.1 与内置摘要不一致",
    )
    return {
        "commit": commit,
        "version": index["version"],
        "bytes": index["bytes"],
        "digest": index["sha256"],
        "manifestSha256": index["manifest_sha256"],
        "modelSha256": index["model_sha256"],
    }


def _unchanged(requested, offer):
    require(
        requested == offer and type(requested["bytes"]) is int,
        CHANGED,
    )


def _checked_zip(raw, offer):
    require(
        len(raw) == offer["bytes"] and sha(raw) == offer["digest"],
        "ProvMO 数据包与发布索引不一致",
    )
    return raw


def _authenticated_model(reads, requested=None, *, probe=False):
    source = ModelSource(reads)
    private = source.identity()
    commit, tree = verified_commit(source.main())
    offer = _model_offer(commit, source.index(tree))
    if not probe and requested is not None:
        _unchanged(requested, offer)
    raw = None
    if probe or requested is not None:
        raw = _checked_zip(source.package(offer), offer)
    if reads.retries:
        require(verified_commit(source.main()) == (commit, tree), CHANGED)
    if probe:
        model(raw, offer["digest"], offer=offer)
        result = "私有仓库读取成功" if private else "当前仓库公开，转为私有后请再次验证"
        return f"已通过授权下载并校验 ProvMO {offer['version']}，未安装。{result}"
    return offer if requested is None else raw


def verify_model_access(*, progress=None):
    """用户单独发起的只读演练。即使仓库仍然公开也强制走授权路径。"""
    return _authenticated_model(ReadBudget(progress), probe=True)


def fetch(channel, requested=None, *, progress=None, plan=None):
    """先检查版本。用户明确选择后单独请求该版本，拒绝检查后换包。"""
    require(channel in BRANCH)
    reads = ReadBudget(progress)
    plan = plan or SoftwarePlan()
    try:
        return _fetch(channel, requested, reads, plan, partial=True)
    except PartialUnsupported:
        if channel != "software":
            raise
        # 完整重读使用新的空仓库，同一时间预算和原确认记录。不对任何校验失败降级。
        if progress:
            progress("Git 不支持增量，正在重新核对并完整读取发布版本")
        return _fetch(channel, requested, reads, plan, partial=False)


def _fetch(channel, requested, reads, plan, *, partial):
    if channel == "model":
        try:
            head = verified_commit(github_main(channel, reads))
        except AccessRequired:
            return _authenticated_model(reads, requested)
    with tempfile.TemporaryDirectory(prefix="autosali-fetch-") as folder:
        root = Path(folder)

        def git(*args, data=None):
            nonlocal partial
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
            env.update(
                GIT_TERMINAL_PROMPT="0",
                GIT_LFS_SKIP_SMUDGE="1",
                GCM_INTERACTIVE="never",
                LC_ALL="C",
            )

            def run(timeout):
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
                        # 只请求清单列明的对象，不把浅克隆的提交误报为已有全部内容。
                        *(
                            ["-c", "fetch.negotiationAlgorithm=noop"]
                            if "--no-write-fetch-head" in args
                            else []
                        ),
                        *args,
                    ],
                    cwd=root,
                    env=env,
                    stdin=subprocess.DEVNULL if data is None else None,
                    input=data,
                    capture_output=True,
                    timeout=timeout,
                    check=True,
                )

            # 只重试读请求，禁止重试备份或安装。
            # 所有 Git 操作都限定于本次临时裸库，无工作副本或远端写入。
            if args[0] in ("fetch", "cat-file", "ls-remote"):

                def read_remote(timeout):
                    try:
                        return run(timeout)
                    except subprocess.CalledProcessError as exc:
                        command_failure(exc)

                result = reads.read(read_remote, timeout=30 if channel == "software" else 90)
                if b"filtering not recognized by server" in (result.stderr or b""):
                    partial = False
                return result.stdout
            try:
                return run(reads.remaining()).stdout
            except (OSError, subprocess.SubprocessError):
                raise ReadError("无法在临时目录读取 Git 文件，请核对本机 Git 和可用空间") from None

        git("init", "--bare", "-q")
        git("remote", "add", "origin", REMOTE[channel])
        installing = channel == "software" and requested is not None
        if channel == "software" and reads.progress:
            reads.progress("正在读取 GitHub 主分支和软件发布标签")
        tags = []
        if installing:
            latest = requested["version"]
            version(latest)
            require(len(latest.split(".")) == 3, "软件版本格式不兼容")
            ref = "refs/tags/v" + latest
            tags.append(f"{ref}:{ref}")
            partial = partial and bool(plan.files)
        options = ["--filter=blob:none"] if partial else []
        git(
            "fetch",
            "--quiet",
            "--no-tags",
            "--depth=1",
            *options,
            "origin",
            "refs/heads/" + BRANCH[channel],
            *tags,
        )
        commit = git("rev-parse", "FETCH_HEAD").decode().strip()
        require(re.fullmatch("[0-9a-f]{40}", commit))
        tree = git("rev-parse", f"{commit}^{{tree}}").decode().strip()
        if channel == "model":
            require(head == (commit, tree), "签名提交与 Git 不一致，" + CHANGED)
        else:
            if reads.progress:
                reads.progress("正在通过 GitHub API 核对提交签名和文件树")
            verify_main(channel, commit, tree, reads)

        def finish(value):
            if reads.retries:
                verify_main(channel, commit, tree, reads)
                if channel == "software":
                    ref = "refs/tags/v" + latest
                    oid = git("rev-parse", ref).strip()
                    require(
                        git("ls-remote", "--refs", "origin", ref)
                        == oid + b"\t" + ref.encode() + b"\n",
                        CHANGED,
                    )
            return value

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
            offer = _model_offer(commit, blob("releases/current.json", 4096))
            if requested is None:
                return finish(offer)
            _unchanged(requested, offer)
            raw = blob(f"releases/ProvMO-{offer['version']}.zip", offer["bytes"])
            return finish(_checked_zip(raw, offer))

        if not installing:
            latest = software_version(blob("pyproject.toml", 128 * 1024))
            version(latest)
            require(len(latest.split(".")) == 3, "软件版本格式不兼容")
        index = software_index(git, latest, commit, fetched=installing, partial=partial)
        offer = {
            "version": latest,
            "commit": commit,
            "digest": index["sha256"],
            "bytes": index["bytes"],
        }
        if installing:
            _unchanged(requested, offer)
        objects = software_tree(git, commit)
        plan.compare(objects, offer)
        if not partial and plan.files:
            plan.summary = f"当前 Git 不支持按文件下载，改用完整包校验（{offer['bytes']:,} 字节）"
        if requested is None:
            return finish(offer)
        if reads.progress:
            reads.progress(plan.summary)
        if partial:
            wanted = sorted({oid for name, oid in objects.items() if name not in plan.reused})
            if wanted:
                git("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "origin", *wanted)
        items = read_objects(git, objects, plan.reused if partial else {})
        require(software_version(items["pyproject.toml"]) == latest, "软件版本与发布摘要不符")
        if reads.progress:
            reads.progress("正在复核签名文件树和完整软件包 SHA-256")
        items[SOURCE] = (commit + "\n").encode()
        raw = package("AutoSali-" + latest, items)
        require(
            len(raw) == offer["bytes"] and sha(raw) == offer["digest"], "软件包与发布摘要不一致"
        )
        return finish(raw)
