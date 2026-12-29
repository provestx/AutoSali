#!/bin/bash
set -euo pipefail
tools="$(cd -P "$(dirname "$0")" && pwd)"
# 升级时由已安装的脚本处理新版源码，工作目录由本机更新器指定。
if [[ "${1:-}" != "--prepare" ]]; then
    cd -P "$tools/.."
fi
if [[ "$(uname -s)" != "Darwin" ]]; then
    printf '需要在 macOS 14 或以上系统使用 Xcode 运行。\n' >&2
    exit 2
fi
case "${1:-}" in
    --verify)
        # verify.command 已单独运行五项检查。验收程序使用不同标识，不复用日常窗口状态。
        swift build -c release --product AutoSali -Xswiftc -DAUTOSALI_MAC_CHECK
        ;;
    ""|--prepare)
        # 常规打包只生成应用。验收请用 verify.command，XCTest 另行运行。
        swift build -c release --product AutoSali
        ;;
    *) exit 2 ;;
esac
bin="$(swift build -c release --show-bin-path)"
out="$(mktemp -d "$PWD/.build/pack.XXXXXXXX")"
app="$out/AutoSali.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources" "$out/AppIcon.iconset"
install -m 755 "$bin/AutoSali" "$app/Contents/MacOS/AutoSali"
install -m 644 Scripts/Info.plist "$app/Contents/Info.plist"
if [[ "${1:-}" == "--verify" ]]; then
    chmod u+w "$app/Contents/Info.plist"
    plutil -replace CFBundleIdentifier -string local.autosali.verify "$app/Contents/Info.plist"
fi
install -m 644 Sources/AutoSaliCore/Resources/review.json "$app/Contents/Resources/review.json"
install -m 644 Sources/AutoSaliCore/Resources/AutoSali.png "$app/Contents/Resources/AutoSali.png"
xcrun swift "$tools/make-icon.swift" "$out/AppIcon.iconset" "$app/Contents/Resources/AutoSali.png"
iconutil --convert icns --output "$app/Contents/Resources/AppIcon.icns" "$out/AppIcon.iconset"
plutil -lint "$app/Contents/Info.plist"
codesign --force --sign - --timestamp=none "$app"
codesign --verify --strict "$app"
printf '本机构建完成，路径为 %s\n' "$app"
