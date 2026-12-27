"""只复用与签名提交的同路径对象一致的本机字节。最终仍须通过完整发布包的 SHA-256。"""

import hashlib
import re
import tomllib
from dataclasses import dataclass, field
from io import BytesIO

from .archive import RESEARCH_PREFIX, package
from .payload import MAX, manifest, read, require, safe_name, sha

SOURCE = "SOURCE_COMMIT.txt"
SUMS = "SHA256SUMS"


def checked_files(root):
    """只读安装清单内的普通文件。其他本机文件不参与比较、搬运或删除。"""
    listing = read(root / SUMS, 512 * 1024)
    files = {}
    total = 0
    for row in listing.decode().splitlines():
        digest, path = row.split("  ", 1)
        safe_name(path)
        file = root / path
        require(len(files) < 1023 and path != SUMS and path not in files)
        require(file.resolve() == file and not file.is_symlink(), "安装目录含链接")
        data = read(file, MAX // 2)
        total += len(data)
        require(total <= MAX and sha(data) == digest, "已安装文件发生变化，禁止自动回退")
        files[path] = data
    require({SOURCE, "pyproject.toml", "start.command", "uv.lock"} <= files.keys())
    require(listing == manifest(files), "安装清单不完整")
    return sha(listing), files


def software_version(data):
    require(0 < len(data) <= 128 * 1024)
    spec = tomllib.loads(data.decode())
    require(spec["project"]["name"] == "autosali", "远程产品标识不匹配")
    return spec["project"]["version"]


def blob_id(data):
    # Git 对象编号只用于匹配签名树。发布校验仍使用 SHA-256。
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def software_tree(git, commit):
    """带 -l 的 ls-tree 会按需拉取所有文件，比较阶段只取路径和对象编号。"""
    objects = {}
    for row in git("ls-tree", "-r", "-z", commit).split(b"\0")[:-1]:
        header, path = row.decode().split("\t", 1)
        if path.startswith(RESEARCH_PREFIX):
            continue
        safe_name(path)
        mode, kind, oid = header.split()
        require(
            mode in ("100644", "100755")
            and kind == "blob"
            and path not in (SOURCE, SUMS)
            and path not in objects
            and re.fullmatch("[0-9a-f]{40}", oid)
        )
        if path == "pyproject.toml":
            require(mode == "100644")
        objects[path] = oid
    require("pyproject.toml" in objects and len(objects) <= 1022)
    return objects


@dataclass
class SoftwarePlan:
    baseline: str | None = None
    files: dict = field(default_factory=dict)
    reused: dict = field(default_factory=dict)
    summary: str = ""

    def compare(self, objects, offer):
        local = self.files
        self.reused = {
            name: local[name]
            for name, oid in objects.items()
            if name in local and blob_id(local[name]) == oid
        }
        if not local:
            warning = "旧版没有可复用清单" if self.baseline else "旧版校验失败，不能自动回退"
            self.summary = f"{warning}。完整下载并校验 {offer['bytes']:,} 字节的发布包"
            return
        added = len(objects.keys() - local.keys())
        removed = len(local.keys() - objects.keys() - {SOURCE})
        changed = len(objects) - len(self.reused) - added
        # 发布 ZIP 使用 ZIP_STORED。占位条目与实物具有相同的路径、索引和清单长度。
        skeleton = dict.fromkeys(objects, b"")
        skeleton[SOURCE] = (offer["commit"] + "\n").encode()
        content = offer["bytes"] - len(package("AutoSali-" + offer["version"], skeleton))
        needed = content - sum(map(len, self.reused.values()))
        require(needed >= 0, "软件包与发布摘要不一致")
        self.summary = (
            f"新增 {added}、修改 {changed}、移除 {removed}、复用 {len(self.reused)} 个文件。"
            f"需下载文件内容 {needed:,} 字节，全量 {content:,} 字节（压缩前）"
        )


def read_objects(git, objects, reused):
    """先批量核对对象类型和大小，再读内容，避免按文件逐个发起远程请求。"""
    items = dict(reused)
    total = sum(map(len, items.values()))
    missing = [path for path in objects if path not in items]
    if not missing:
        return items
    query = "".join(objects[name] + "\n" for name in missing).encode()
    rows = git("cat-file", "--batch-check", data=query).splitlines()
    require(len(rows) == len(missing))
    sizes = []
    for path, row in zip(missing, rows, strict=True):
        oid, kind, size = row.decode().split()
        size = int(size)
        total += size
        require(oid == objects[path] and kind == "blob" and 0 < size < MAX // 2 and total < MAX)
        sizes.append(size)
    output = BytesIO(git("cat-file", "--batch", data=query))
    for name, header, size in zip(missing, rows, sizes, strict=True):
        require(output.readline() == header + b"\n")
        raw = output.read(size)
        require(output.read(1) == b"\n" and blob_id(raw) == objects[name], "下载文件与签名树不符")
        items[name] = raw
    require(not output.read(1))
    return items
