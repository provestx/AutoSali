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
if [[ -f SHA256SUMS ]]; then
  printf '正在核对本版文件…\n'
  shasum -a 256 -c SHA256SUMS >/dev/null || {
    printf '版本文件已变更或不完整。请重新解压到新目录。\n' >&2
    exit 1
  }
fi
clean=(/usr/bin/env -i HOME="$HOME" USER="$(id -un)" LOGNAME="$(id -un)" LANG=en_US.UTF-8
  PATH="$PATH" TMPDIR="${TMPDIR:-/tmp}" AUTOSALI_ENV=demo)
if [[ "$mode" == desktop && -x .venv/bin/python && -f .tools/desktop-ready &&
      "$(< .tools/desktop-ready)" == "$(uname -m)" ]]; then
  exec "${clean[@]}" "$PWD/.venv/bin/python" -I -m autosali.local desktop
fi
case "$(uname -m)" in
  arm64)
    asset=f3/a7/a8d7b074798c7fb3b26b37584b8fe2e29df2ccdc24ce7902caab2a53edbf/uv-0.13.9-py3-none-macosx_11_0_arm64.whl
    digest=66c512266d633bef48384a1f53003f41f2a8e7b36fe6e7fbfd3e0fd52d96fa63 ;;
  x86_64)
    asset=1e/db/08e9ef4879bd667e6d7b4705e594e5bd3e4585f10fc63cb16b9fa2fac63e/uv-0.13.9-py3-none-macosx_10_12_x86_64.whl
    digest=c16ed11e013557536b3e60065f1b912f6407bd6518e041b961e23ef9e6b4fbf5 ;;
  *) printf '未支持的处理器。\n' >&2; exit 2 ;;
esac
mkdir -p .tools
stage="$(mktemp -d "$PWD/.tools/install.XXXXXXXX")"
wheel="$PWD/.tools/${asset##*/}"
if [[ ! -f "$wheel" ]]; then
  printf '首次启动需要联网安装 Python 3.12 和本地依赖，可能需要几分钟…\n'
  curl -q --fail --silent --show-error --location --proto '=https' --tlsv1.2 --retry 2 \
    "https://files.pythonhosted.org/packages/$asset" -o "$stage/tool.whl"
  mv "$stage/tool.whl" "$wheel"
fi
if [[ "$(shasum -a 256 < "$wheel" | cut -d' ' -f1)" != "$digest" ]]; then
  printf '依赖校验未通过，请换用完整版本包。\n' >&2
  exit 1
fi
unzip -p "$wheel" 'uv-0.13.9.data/scripts/uv' > "$stage/uv"
chmod 700 "$stage/uv"
mv "$stage/uv" .tools/uv
rmdir "$stage"
"${clean[@]}" "$PWD/.tools/uv" sync --locked --python 3.12 --managed-python --no-dev \
  --no-config --extra local --extra research
if [[ "$mode" == desktop ]]; then
  uname -m > .tools/desktop-ready
fi
if [[ "$mode" == recover ]]; then
  exec "${clean[@]}" "$PWD/.venv/bin/python" -I -m autosali.updates --recover
fi
if [[ "$mode" == update ]]; then
  exec "${clean[@]}" PATH="$PATH:/opt/homebrew/bin:/usr/local/bin" \
    "$PWD/.venv/bin/python" -I -m autosali.updates --terminal
fi
exec "${clean[@]}" "$PWD/.venv/bin/python" -I -m autosali.local "$mode"
