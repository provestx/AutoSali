"""只从指定 Git 提交构建可复核的 Mac 源码包，不读取工作区中的运行数据。"""

import argparse
import hashlib
import io
import json
import plistlib
import subprocess
import tarfile
import tomllib
from pathlib import Path, PurePosixPath

from autosali.updates.archive import SOFTWARE_PATHS, write
from autosali.updates.payload import version

ROOT = Path(__file__).resolve().parents[1]
STANDALONE = {
    "uv.lock",
    "scripts/ModeLink.swift",
    ".gitignore",
    "pyproject.toml",
    "start.command",
    "account.command",
    "api.command",
    "update.command",
    "history.command",
    "backup.command",
    "recover.command",
}
DATA = {
    "docs/components-v1/abi/schema.json",
    "docs/components-v1/abi/mode-index.schema.json",
    "docs/components-v1/abi/modules.schema.json",
    "docs/components-v1/abi/explore.schema.json",
    "docs/components-v1/abi/model-1.json",
    "docs/components-v1/abi/model-2.json",
    "docs/components-v1/abi/strategy-1.json",
    "docs/components-v1/abi/strategy-2.json",
    "docs/components-v1/component.schema.json",
    "docs/components-v1/observation.schema.json",
    "docs/components-v1/examples/observation.json",
    "docs/components-v1/examples/strategy.json",
    "docs/components-v1/examples/model.json",
    "macos/Scripts/DMGLauncher.m",
    "macos/Sources/AutoSaliCore/Resources/review.json",
    "macos/Sources/AutoSaliCore/Resources/AutoSali.png",
    "macos/Scripts/AutoSali.svg",
    "macos/Scripts/Info.plist",
    "src/autosali/okx/reviewed_notices.json",
}


def allowed(name: str) -> bool:
    path = PurePosixPath(name)
    if name in STANDALONE | DATA:
        return True
    if (
        path.is_absolute()
        or not path.parts
        or any(
            p.startswith(".")
            or p in ("data", "var", "reports", "pg16", "backups", "history", "dist")
            for p in path.parts
        )
    ):
        return False
    root = path.parts[0]
    if path.suffix == ".md":
        return len(path.parts) == 1 or root in {"docs", "macos"}
    if path.parent == PurePosixPath("docs/evidence"):
        return path.suffix in {".json", ".csv"}
    return path.suffix in {
        "src": {".py", ".sql"},
        "tests": {".py"},
        "macos": {".swift", ".sh", ".command"},
        "scripts": {".py", ".sh"},
    }.get(root, set())


def committed():
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    archive = subprocess.check_output(
        ["git", "archive", "--format=tar", revision, *SOFTWARE_PATHS], cwd=ROOT
    )
    items = {}
    with tarfile.open(fileobj=io.BytesIO(archive)) as files:
        for entry in files:
            if entry.isdir():
                continue
            if not entry.isfile() or not allowed(entry.name) or entry.size > 512 * 1024:
                raise ValueError("须人工核对发布范围 " + entry.name)
            items[entry.name] = files.extractfile(entry).read()
    if not STANDALONE | DATA <= items.keys():
        raise ValueError("发布文件不完整")
    review = json.loads(items["macos/Sources/AutoSaliCore/Resources/review.json"])
    if (
        review.get("mode") != "offline"
        or review.get("orderAccess") is not False
        or review.get("accountVerified") is not False
        or review.get("account") is not None
    ):
        raise ValueError("快照不是无账户离线样本")
    version = tomllib.loads(items["pyproject.toml"].decode())["project"]["version"]
    if version != plistlib.loads(items["macos/Scripts/Info.plist"])["CFBundleShortVersionString"]:
        raise ValueError("前后端版本不同")
    items["SOURCE_COMMIT.txt"] = (revision + "\n").encode()
    return f"AutoSali-{version}", items


def tag_release(output, items):
    """仅创建本机附注标签。维护者验证后单独推送，绝不移动已存在标签。"""
    revision = items["SOURCE_COMMIT.txt"].decode().strip()
    number = output.stem.removeprefix("AutoSali-")
    version(number)
    raw = output.read_bytes()
    index = {
        "schema": "autosali.release.v1",
        "version": number,
        "commit": revision,
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    subprocess.run(
        ["git", "tag", "-a", "v" + number, "-m", json.dumps(index, sort_keys=True), revision],
        cwd=ROOT,
        check=True,
    )


if __name__ == "__main__":
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument("--tag", action="store_true", help="同时生成带整包 SHA-256 的本机发布标签")
    args = options.parse_args()
    label, items = committed()
    output = write(ROOT / "dist", label, items)
    print(hashlib.sha256(output.read_bytes()).hexdigest(), output.name)
    if args.tag:
        tag_release(output, items)
