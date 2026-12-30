#!/bin/bash
# macOS 系统 Bash 3.2。用固定版本的 uv 和独立虚拟环境运行，不读取 .env。
set -euo pipefail
umask 077
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
cd -P "$(dirname "$0")/.."
case "${1:-}" in
  public|account|api|backup|history|update|recover|desktop) mode="$1" ;;
  *) printf '请使用版本目录中的命令文件。\n' >&2; exit 2 ;;
esac
if [[ "${AUTOOKX_ENV-demo}" != demo || -n "${AUTOOKX_LIVE_KEY+x}${AUTOOKX_BASE_URL+x}${AUTOOKX_WS_URL+x}" ||
      "${AUTOSALI_ENV-demo}" != demo || -n "${AUTOSALI_LIVE_KEY+x}${AUTOSALI_BASE_URL+x}${AUTOSALI_WS_URL+x}" ]]; then
  printf '检测到环境或站点覆盖。请在干净终端启动，仅支持全球站模拟环境。\n' >&2
  exit 2
fi
if [[ "$(uname -s)" != Darwin ]] || (( $(sw_vers -productVersion | cut -d. -f1) < 14 )); then
  printf '需要 macOS 14 或以上系统。\n' >&2
  exit 2
fi
if ! /usr/bin/xcrun --find swift >/dev/null 2>&1; then
  printf '请先安装 Xcode 命令行工具（xcode-select --install），再重新运行。\n' >&2
  exit 2
fi
if [[ ! -d .git || -e SOURCE_COMMIT.txt || -e SHA256SUMS ]]; then
  if [[ ! -s SHA256SUMS || -L SHA256SUMS || ! -s SOURCE_COMMIT.txt || -L SOURCE_COMMIT.txt ]] ||
      ! grep -Eq '^[a-f0-9]{40}$' SOURCE_COMMIT.txt ||
      ! grep -Eq '^[a-f0-9]{64}  SOURCE_COMMIT\.txt$' SHA256SUMS; then
    printf '正式包缺少有效来源或校验清单。请核对发行页摘要，重新解压完整包。\n' >&2
    exit 1
  fi
  printf '正在核对本版文件…\n'
  shasum -a 256 -c SHA256SUMS >/dev/null || {
    printf '版本文件已变更或不完整。请重新解压到新目录。\n' >&2
    exit 1
  }
fi
clean=(/usr/bin/env -i HOME="$HOME" USER="$(id -un)" LOGNAME="$(id -un)" LANG=en_US.UTF-8
  PATH="$PATH" TMPDIR="${TMPDIR:-/tmp}" AUTOSALI_ENV=demo)
"${clean[@]}" /bin/bash "$PWD/scripts/bootstrap.sh" "$mode"
if [[ "$mode" == recover ]]; then
  exec "${clean[@]}" "$PWD/.venv/bin/python" -I -m autosali.updates --recover
fi
if [[ "$mode" == update ]]; then
  exec "${clean[@]}" PATH="$PATH:/opt/homebrew/bin:/usr/local/bin" \
    "$PWD/.venv/bin/python" -I -m autosali.updates --terminal
fi
exec "${clean[@]}" "$PWD/.venv/bin/python" -I -m autosali.local "$mode"
