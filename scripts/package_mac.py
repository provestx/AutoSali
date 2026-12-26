"""只打包本机验收使用的源码、脚本和冻结快照。禁止包含个人报告和数据库。"""

import hashlib
import json
import stat
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
RESOURCE = "Sources/AutoSaliCore/Resources/review.json"


def package(mac: Path, destination: Path) -> str:
    names = ["Package.swift", "README.md", "verify.command"]
    include = {"Scripts/build-mac.sh", "Scripts/verify.sh", "Scripts/Info.plist", RESOURCE}
    include.update(
        {
            "Sources/AutoSaliCore/Resources/ProvMO.json",
            "Sources/AutoSaliCore/Resources/ProvMO-0.1.model.json",
        }
    )
    for folder in ("Scripts", "Sources", "Tests"):
        for path in (mac / folder).rglob("*.swift"):
            include.add(path.relative_to(mac).as_posix())
    if (
        not {
            "Scripts/ProbeSocket.swift",
            "Sources/AutoSali/MacCheck.swift",
            "Sources/AutoSaliContracts/ContractCheck.swift",
            "Sources/AutoSaliCheck/Runner.swift",
        }
        <= include
    ):
        raise ValueError("缺少本机验收代码")
    payload = {}
    for name in names + sorted(include):
        path = mac / name
        if path.is_symlink() or not path.resolve().is_relative_to(mac.resolve()):
            raise ValueError("验收包不能引用外部路径")
        payload[name] = path.read_bytes()

    review = json.loads(payload[RESOURCE])
    if (
        review.get("mode") != "offline"
        or review.get("orderAccess") is not False
        or review.get("accountVerified") is not False
        or review.get("account") is not None
    ):
        raise ValueError("只允许无账户的离线快照")
    payload["SHA256SUMS"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in payload.items()
    ).encode()
    destination.parent.mkdir(exist_ok=True, parents=True)
    with ZipFile(destination, "x") as archive:
        for name, data in payload.items():
            # 固定包内时间，避免两次打包的差异来自机器时钟。
            info = ZipInfo(f"AutoSali-Mac-0.4.0/{name}", date_time=(2026, 12, 26, 16, 46, 0))
            info.create_system = 3
            mode = 0o755 if name.endswith((".sh", ".command")) else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=9)
    return hashlib.sha256(destination.read_bytes()).hexdigest()


if __name__ == "__main__":
    output = ROOT / "dist" / "AutoSali-Mac-0.4.0.zip"
    print(package(ROOT / "macos", output), output.name)
