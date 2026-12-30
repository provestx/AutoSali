#!/bin/bash
# 旧 GUI 不可用时从已核验的 0.6.10 完整包运行。禁止启动交易后台。
set -euo pipefail
umask 077
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
fail() { printf '%s\n' "$1" >&2; exit 1; }
[[ "$(uname -s)" == Darwin && "$(uname -m)" == arm64 ]] || fail '需要 Apple 芯片 Mac。'
[[ "$#" -le 1 ]] || fail '只接受原 0.6.9 的绝对目录。'
new="$(cd -P "$(dirname "$0")/.." && pwd)"
old="${1:-$HOME/Library/Application Support/AutoSali/Versions/AutoSali-0.6.9}"
[[ "$old" == /* && -d "$old" && -O "$old" && ! -L "$old" && "$old" != "$new" ]] ||
  fail '没有找到原 0.6.9。请核对原版实际运行目录，不能选择新版目录。'
[[ "$old" == "$(cd -P "$old" && pwd)" ]] || fail '原版目录含链接。'
[[ -z "${AUTOSALI_HOME+x}${AUTOOKX_HOME+x}" && "${AUTOSALI_ENV-demo}" == demo &&
   "${AUTOOKX_ENV-demo}" == demo ]] || fail '请使用没有环境或数据目录覆盖的终端。'
cd "$new"
[[ -f SHA256SUMS && ! -L SHA256SUMS && -f SOURCE_COMMIT.txt ]] || fail '请使用已独立核对摘要的完整发行包。'
shasum -a 256 -c SHA256SUMS >/dev/null || fail '新版清单验证失败。'
cd "$old"
[[ -x .venv/bin/python && ! -L .venv && -f SHA256SUMS && ! -L SHA256SUMS &&
   "$(shasum -a 256 < SHA256SUMS | cut -d' ' -f1)" == 48ab0722235cba6aefa7ca04f2275e25a2b0c9adfc2f3487241c5dff1bd60494 ]] ||
  fail '原 0.6.9 运行环境或正式清单不符，未启动其他服务。'
shasum -a 256 -c SHA256SUMS >/dev/null || fail '旧版安装文件发生变化，已中止。'
exec /usr/bin/env -i HOME="$HOME" USER="$(id -un)" LOGNAME="$(id -un)" LANG=en_US.UTF-8 \
  PATH="$PATH" TMPDIR="${TMPDIR:-/tmp}" AUTOSALI_ENV=demo "$old/.venv/bin/python" -IB "$new/scripts/upgrade069.py"
