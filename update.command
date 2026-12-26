#!/bin/bash
set -euo pipefail
umask 077
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
cd -P "$(dirname "$0")"
if [[ "$(uname -s)" != Darwin ]] || ! xcrun --find python3 >/dev/null 2>&1; then
  printf '请在安装了 Xcode 命令行工具的 Mac 上更新。\n' >&2
  exit 2
fi
exec /usr/bin/python3 -I scripts/update.py
