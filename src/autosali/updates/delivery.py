"""向私有仓库请求数据。只使用独立的临时裸库，不检出或运行远端代码。"""

import os
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path

from autosali.settings import LEGACY, PREFIX, Rejected

from .archive import RESEARCH_PREFIX, write
from .payload import MAX, require, safe_name, version

REMOTE = "https://github.com/provestx/autookx.git"
BRANCH = {"software": "dev/mac-backend", "model": "research/offline-okx-03"}
RELEASES = "research/offline03/releases"
MODEL_NAME = re.compile(r"ProvMO-([0-9.]+)\.zip")


def fetch(channel, requested=None):
    """先检查版本。用户明确选择后单独请求该版本，拒绝检查后换包。"""
    require(channel in BRANCH)
    with tempfile.TemporaryDirectory(prefix="autosali-fetch-") as folder:
        root = Path(folder)

        def git(*args):
            env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith((PREFIX, LEGACY, "GIT_", "PG"))
            }
            env.update(GIT_TERMINAL_PROMPT="0", GIT_LFS_SKIP_SMUDGE="1", GIT_CONFIG_NOSYSTEM="1")
            try:
                return subprocess.run(
                    [
                        "git",
                        "-c",
                        "core.hooksPath=/dev/null",
                        "-c",
                        "fetch.recurseSubmodules=false",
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
                    "未能读取 GitHub 私有仓库，请检查网络与 Git 授权，或选择本机 ZIP"
                ) from None

        git("init", "--bare", "-q")
        git("remote", "add", "origin", REMOTE)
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
        if channel == "model":
            choices = {}
            for filename in (
                git("ls-tree", "-z", "--name-only", commit + ":" + RELEASES).decode().split("\0")
            ):
                match = MODEL_NAME.fullmatch(filename)
                if match:
                    value = match.group(1)
                    choices[version(value)] = value
            require(choices, "研究线尚无可用模型包")
            latest = choices[max(choices)]
        else:
            spec = tomllib.loads(git("show", commit + ":pyproject.toml").decode())
            require(spec["project"]["name"] == "autosali", "远程产品标识不匹配")
            latest = spec["project"]["version"]
            version(latest)
        offer = {"version": latest, "commit": commit}
        if requested is None:
            return offer
        require(requested == offer, "远程版本已变更，请重新检查并核对摘要")
        if channel == "model":
            target = f"{commit}:{RELEASES}/ProvMO-{latest}.zip"
            require(0 < int(git("cat-file", "-s", target)) <= MAX)
            return git("cat-file", "blob", target)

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
        return write(root, "AutoSali-" + latest, items).read_bytes()
