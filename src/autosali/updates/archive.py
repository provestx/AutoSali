"""本机和 Git 只读检出共用可逐字节复现的归档。"""

import hashlib
import stat
from io import BytesIO
from zipfile import ZipFile, ZipInfo

# 仅排除仓库根目录的独立研究档案。应用内的 src/autosali/research 仍必须打包。
RESEARCH_PREFIX = "research/"
SOFTWARE_PATHS = ("--", ".", f":(top,exclude){RESEARCH_PREFIX}**")


def write(folder, name, items):
    folder.mkdir(parents=True, exist_ok=True)
    destination = folder / f"{name}.zip"
    with destination.open("xb") as file:
        file.write(package(name, items))
    return destination


def package(name, items):
    output = BytesIO()
    manifest = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {path}\n" for path, data in sorted(items.items())
    ).encode()
    with ZipFile(output, "w") as archive:
        for path, data in sorted({**items, "SHA256SUMS": manifest}.items()):
            info = ZipInfo(f"{name}/{path}", date_time=(2026, 12, 26, 18, 0, 0))
            info.create_system = 3
            mode = 0o755 if path.endswith((".sh", ".command")) else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(info, data)
    return output.getvalue()
