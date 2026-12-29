"""从当前提交的完整软件包制作可拖拽安装的 macOS 磁盘映像。"""

import hashlib
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from autosali.updates.archive import write
from autosali.updates.payload import manifest, require, version

ROOT = Path(__file__).resolve().parents[1]


def stage(volume, package, executable, icon):
    """启动器与实际 SwiftUI 应用使用不同的标识，保留一个前台应用图标。"""
    label = package.stem
    number = label.removeprefix("AutoSali-")
    version(number)
    with ZipFile(package) as archive:
        files = {name.removeprefix(label + "/"): archive.read(name) for name in archive.namelist()}
        sums = files.pop("SHA256SUMS")
        require(len(files) + 1 == len(archive.namelist()) and sums == manifest(files))
    info = plistlib.loads(files["macos/Scripts/Info.plist"])
    require(info["CFBundleShortVersionString"] == number)
    info.update(
        CFBundleIdentifier="local.autosali.launcher",
        LSUIElement=True,
        LSArchitecturePriority=["arm64", "x86_64"],
        NSHighResolutionCapable=True,
        AutoSaliPackageSHA256=hashlib.sha256(package.read_bytes()).hexdigest(),
        AutoSaliManifestSHA256=hashlib.sha256(sums).hexdigest(),
    )
    volume.mkdir()
    app = volume / "AutoSali.app"
    contents = app / "Contents"
    binary = contents / "MacOS" / "AutoSali"
    resources = contents / "Resources"
    resources.mkdir(parents=True)
    binary.parent.mkdir()
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    shutil.copyfile(executable, binary)
    binary.chmod(0o755)
    shutil.copyfile(icon, resources / "AppIcon.icns")
    shutil.copyfile(package, resources / "AutoSali.zip")
    (resources / "desktop.sh").write_bytes(files["scripts/desktop.sh"])
    for path in volume.rglob("*"):
        if path != binary:
            path.chmod(0o755 if path.is_dir() else 0o644)
    return app


def main():
    from package_release import committed

    if sys.platform != "darwin":
        raise SystemExit("本构建入口需要 macOS 和 Apple 命令行开发工具")
    label, items = committed()
    output = ROOT / "dist" / (label + ".dmg")
    output.parent.mkdir(exist_ok=True)
    if output.exists():
        raise FileExistsError(output)

    def run(*args):
        subprocess.run(args, check=True)

    with TemporaryDirectory() as name:
        temp = Path(name)
        package = write(temp, label, items)
        source, artwork = temp / "DMGLauncher.m", temp / "make-icon.swift"
        source.write_bytes(items["macos/Scripts/DMGLauncher.m"])
        artwork.write_bytes(items["macos/Scripts/make-icon.swift"])
        binary, icon = temp / "launcher", temp / "AppIcon.icns"
        run(
            "xcrun",
            "clang",
            "-O2",
            "-arch",
            "arm64",
            "-arch",
            "x86_64",
            "-mmacosx-version-min=14.0",
            "-framework",
            "AppKit",
            "-framework",
            "Foundation",
            source,
            "-o",
            binary,
        )
        icons = temp / "AppIcon.iconset"
        icons.mkdir()
        logo = temp / "AutoSali.png"
        logo.write_bytes(items["macos/Sources/AutoSaliCore/Resources/AutoSali.png"])
        run("xcrun", "swift", artwork, icons, logo)
        run("iconutil", "-c", "icns", "-o", icon, icons)
        volume = temp / "volume"
        app = stage(volume, package, binary, icon)
        run("codesign", "--force", "--sign", "-", "--timestamp=none", app)
        run("codesign", "--verify", "--strict", app)
        (volume / "Applications").symlink_to("/Applications")
        image = temp / output.name
        run(
            "hdiutil",
            "create",
            "-fs",
            "HFS+",
            "-volname",
            "AutoSali",
            "-srcfolder",
            volume,
            "-format",
            "UDZO",
            image,
        )
        run("hdiutil", "verify", image)
        with image.open("rb") as src, output.open("xb") as dst:
            shutil.copyfileobj(src, dst)
    print(hashlib.sha256(output.read_bytes()).hexdigest(), output.name)


if __name__ == "__main__":
    main()
