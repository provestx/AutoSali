"""只从指定 Git 提交构建可复核的 Mac 源码包，不读取工作区中的运行数据。"""

import hashlib
import io
import json
import plistlib
import stat
import subprocess
import tarfile
import tomllib
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
STANDALONE = {
    "uv.lock",
    ".gitignore",
    "pyproject.toml",
    "start.command",
    "account.command",
    "api.command",
    "update.command",
    "history.command",
    "backup.command",
}
DATA = {
    "macos/Sources/AutoSaliCore/Resources/review.json",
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
    archive = subprocess.check_output(["git", "archive", "--format=tar", revision], cwd=ROOT)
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


def write(folder, name, items):
    folder.mkdir(parents=True, exist_ok=True)
    destination = folder / f"{name}.zip"
    manifest = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {path}\n" for path, data in sorted(items.items())
    ).encode()
    with ZipFile(destination, "x") as archive:
        for path, data in sorted({**items, "SHA256SUMS": manifest}.items()):
            info = ZipInfo(f"{name}/{path}", date_time=(2026, 12, 26, 18, 0, 0))
            info.create_system = 3
            mode = 0o755 if path.endswith((".sh", ".command")) else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=9)
    return destination


if __name__ == "__main__":
    output = write(ROOT / "dist", *committed())
    print(hashlib.sha256(output.read_bytes()).hexdigest(), output.name)
