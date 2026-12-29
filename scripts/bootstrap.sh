#!/bin/bash
# Bash 3.2。只准备当前版本的独立环境，绝不调用其他版本的 Python、uv 或启动命令。
set -euo pipefail
umask 077

verified_wheel() {
  [[ -f "$1" && ! -L "$1" && -O "$1" ]] &&
    [[ "$(shasum -a 256 < "$1" | cut -d' ' -f1)" == "$digest" ]]
}

# 只限时等待本次创建的准备进程，不向已有应用或服务发送信号。
bounded_run() {
  local limit="$1" elapsed=0 pid
  shift
  "$@" &
  pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    if (( elapsed >= limit * 4 )); then
      kill -TERM "$pid" 2>/dev/null || true
      sleep 2
      kill -KILL "$pid" 2>/dev/null || true
      wait "$pid" 2>/dev/null || true
      return 124
    fi
    sleep 0.25
    elapsed=$((elapsed + 1))
  done
  wait "$pid"
}

download_wheel() {
  # 只续传本次私有暂存目录中的字节。仅在确有下载进展且到达单次时限时延长。
  local attempt code status before=0 received=0 errors=0
  for attempt in 1 2 3 4 5 6; do
    printf '启动阶段：下载工具（已收 %d KiB，第 %d/6 段，每段至多 120 秒）\n' "$((received / 1024))" "$attempt"
    status=0
    code="$(curl -q --fail --silent --show-error --location --proto '=https' \
      --proto-redir '=https' --tlsv1.2 --connect-timeout 12 --max-time 120 \
      --speed-limit 1024 --speed-time 25 --continue-at - --write-out '%{http_code}' \
      "https://files.pythonhosted.org/packages/$asset" -o "$stage/tool.whl")" || status=$?
    if [[ "$status" == 0 ]]; then
      verified_wheel "$stage/tool.whl" || return 13
      return 0
    fi
    case "$status:$code" in
      5:*|6:*|7:*|18:*|28:*|52:*|55:*|56:*|92:*|22:408|22:500|22:502|22:503|22:504) ;;
      *) return 14 ;;
    esac
    if [[ -f "$stage/tool.whl" ]]; then received="$(wc -c < "$stage/tool.whl")"; fi
    if [[ "$status" != 28 ]] || (( received - before < 65536 )); then
      errors=$((errors + 1))
      if (( errors >= 2 )); then return 14; fi
      sleep 2
    fi
    before="$received"
  done
  return 14
}

prepare_wheel() {
  local candidate
  local candidates=("$PWD/.tools/$wheel" "$origin/.tools/$wheel")
  if [[ -n "$versions" ]]; then
    candidates+=("$versions"/AutoSali-*/.tools/"$wheel")
  fi
  if ! verified_wheel "$cache/$wheel"; then
    # 仅允许同名且摘要一致的正式 wheel。未完成的 install.* 和 .venv 均不参与。
    for candidate in "${candidates[@]}"; do
      if verified_wheel "$candidate"; then
        cp "$candidate" "$stage/tool.whl"
        verified_wheel "$stage/tool.whl" || return 13
        break
      fi
    done
    if [[ ! -f "$stage/tool.whl" ]]; then download_wheel || return $?; fi
    [[ ! -L "$cache/$wheel" && ! -d "$cache/$wheel" ]] || return 13
    mv -f "$stage/tool.whl" "$cache/$wheel"
  fi
  # 仅解包在本次私有目录中重新核实的副本。
  cp "$cache/$wheel" "$stage/checked.whl"
  verified_wheel "$stage/checked.whl" || return 13
  printf '启动阶段：工具摘要已核对\n'
  unzip -p "$stage/checked.whl" 'uv-0.13.9.data/scripts/uv' > "$stage/uv"
  chmod 700 "$stage/uv"
  [[ ! -L .tools/uv && ! -d .tools/uv ]] || return 13
  mv -f "$stage/uv" .tools/uv
}

verify_runtime() {
  bounded_run 15 .venv/bin/python -I -c '
import importlib.metadata as md, importlib.util as util, sys, tomllib
from pathlib import Path
version = tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
ok = (sys.version_info[:2] == (3, 12)
      and Path(sys.prefix).resolve() == Path(".venv").resolve()
      and md.version("autosali") == version
      and Path(util.find_spec("autosali").origin).resolve() == Path("src/autosali/__init__.py").resolve()
      and all(util.find_spec(m) for m in ("psycopg","httpx","websockets","msgspec","numpy","polars","pgserver"))
      and (sys.platform != "darwin" or util.find_spec("keyring") is not None))
sys.exit(0 if ok else 1)' >/dev/null 2>&1
}

sync_runtime() {
  local rc=0
  local args=("$PWD/.tools/uv" sync --locked --python 3.12 --managed-python --no-dev
    --no-config --no-build --link-mode clone --extra local --extra research)
  printf '启动阶段：离线同步锁定依赖\n'
  bounded_run 90 "${args[@]}" --offline > "$stage/sync.log" 2>&1 || rc=$?
  if [[ "$rc" != 0 ]]; then
    [[ "$rc" != 124 ]] || return 15
    grep -Eiq 'offline|network connectivity is disabled|not (found|available) in the cache|no interpreter found' \
      "$stage/sync.log" || return 15
    printf '启动阶段：联网补齐缺少的依赖（最多 180 秒）\n'
    UV_HTTP_TIMEOUT=30 UV_HTTP_RETRIES=1 bounded_run 180 "${args[@]}" > "$stage/sync.log" 2>&1 || return 15
  fi
  verify_runtime || return 15
}

cleanup_runtime_stage() {
  rm -f "$1"/{tool.whl,checked.whl,uv,sync.log,arch,lock}
  rmdir "$1"
}

prepare_runtime() (
  local mode="$1" arch asset digest wheel stage cache versions origin fingerprint
  arch="$(uname -m)"
  origin="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  case "$arch" in
    arm64)
      asset=f3/a7/a8d7b074798c7fb3b26b37584b8fe2e29df2ccdc24ce7902caab2a53edbf/uv-0.13.9-py3-none-macosx_11_0_arm64.whl
      digest=66c512266d633bef48384a1f53003f41f2a8e7b36fe6e7fbfd3e0fd52d96fa63 ;;
    x86_64)
      asset=1e/db/08e9ef4879bd667e6d7b4705e594e5bd3e4585f10fc63cb16b9fa2fac63e/uv-0.13.9-py3-none-macosx_10_12_x86_64.whl
      digest=c16ed11e013557536b3e60065f1b912f6407bd6518e041b961e23ef9e6b4fbf5 ;;
    *) printf '未支持的处理器。\n' >&2; exit 2 ;;
  esac
  [[ ! -L .tools && ! -L .venv ]] || exit 13
  mkdir -p .tools
  [[ -O .tools ]] || exit 13
  fingerprint="$(shasum -a 256 pyproject.toml uv.lock | shasum -a 256 | cut -d' ' -f1)"
  if [[ "$mode" == desktop && -x .venv/bin/python && -f .tools/desktop-ready &&
        -f .tools/desktop-lock && "$(< .tools/desktop-ready)" == "$arch" &&
        "$(< .tools/desktop-lock)" == "$fingerprint" ]] && verify_runtime; then
    printf '启动阶段：已核实本版运行环境\n'
    exit 0
  fi
  versions="$HOME/Library/Application Support/AutoSali/Versions"
  cache="$PWD/.tools"
  if [[ "${PWD%/*}" == "$versions" && -O "$versions" && ! -L "$versions" ]]; then
    cache="${versions%/*}/Tools"
    mkdir -p "$cache"
    [[ -O "$cache" && ! -L "$cache" ]] || exit 13
  else
    versions=""
  fi
  wheel="${asset##*/}"
  stage="$(mktemp -d "$PWD/.tools/install.XXXXXXXX")"
  # macOS Bash 3.2 异常退出时可能已弹出局部变量。只绑定本次私有目录，避免误用外层同名变量。
  trap "$(printf 'cleanup_runtime_stage %q' "$stage")" EXIT
  printf '启动阶段：核对本机组件缓存\n'
  prepare_wheel
  sync_runtime
  if [[ "$mode" == desktop || "$mode" == prepare ]]; then
    printf '%s\n' "$arch" > "$stage/arch"
    printf '%s\n' "$fingerprint" > "$stage/lock"
    mv -f "$stage/lock" .tools/desktop-lock
    mv -f "$stage/arch" .tools/desktop-ready
  fi
)

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  export PATH=/usr/bin:/bin:/usr/sbin:/sbin
  prepare_runtime "$1"
fi
