#!/bin/bash
# 由已安装的 AutoSali.app 在后台调用，不打开终端，不写入应用包。
set -euo pipefail
umask 077
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
export LANG=en_US.UTF-8
[[ "$#" == 3 && "$1" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ && "$2" =~ ^[0-9a-f]{64}$ && "$3" =~ ^[0-9a-f]{64}$ ]] || exit 13
[[ "$(uname -s)" == Darwin ]] || exit 11
resources="$(cd -P "$(dirname "$0")" && pwd)"
case "$resources" in /Volumes/*|*/AppTranslocation/*) exit 10 ;; esac
parent="$HOME/Library/Application Support/AutoSali"
versions="$parent/Versions"
mkdir -p "$versions"
for folder in "$parent" "$versions"; do
  [[ -d "$folder" && -O "$folder" && ! -L "$folder" ]] || exit 13
  chmod 700 "$folder"
done
# 只为本机保留最近一次构建诊断。后台运行的输出不进入此文件。
log="$(mktemp "$parent/.launch.XXXXXXXX")"
mv -f "$log" "$parent/launch.log"
exec >> "$parent/launch.log" 2>&1
if ! /usr/bin/xcrun --find swift >/dev/null 2>&1; then
  /usr/bin/xcode-select --install || true
  exit 11
fi
base="AutoSali-$1"
release="$versions/$base"
if [[ ! -e "$release" && ! -L "$release" ]]; then
  archive="$resources/AutoSali.zip"
  [[ "$(shasum -a 256 < "$archive" | cut -d' ' -f1)" == "$2" ]] || exit 13
  stage="$(mktemp -d "$versions/.install.XXXXXXXX")"
  /usr/bin/ditto -x -k "$archive" "$stage" || exit 13
  [[ -d "$stage/$base" && ! -L "$stage/$base" ]] || exit 13
  (cd "$stage/$base" && shasum -a 256 -c SHA256SUMS > /dev/null) || exit 13
  chmod 700 "$stage/$base"
  mv "$stage/$base" "$release"
  rmdir "$stage"
fi
[[ -d "$release" && ! -L "$release" && -O "$release" ]] || exit 13
cd -P "$release"
[[ "$(shasum -a 256 < SHA256SUMS | cut -d' ' -f1)" == "$3" ]] || exit 13
shasum -a 256 -c SHA256SUMS > /dev/null || exit 13
exec /bin/bash scripts/mac.sh desktop
