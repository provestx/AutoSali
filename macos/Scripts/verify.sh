#!/bin/bash
# 从 verify.command 启动，由该入口隔离运行环境。
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
root="$PWD"
export TMPDIR="${TMPDIR:-/tmp}"
if [[ -z "${DEVELOPER_DIR:-}" ]]; then unset DEVELOPER_DIR; fi
work="$(mktemp -d "${TMPDIR%/}/sali-verify.XXXXXXXX")"
report="$work/report"
bundle="$root/AutoSali-report-$(TZ=Asia/Shanghai date +%Y%m%d-%H%M%S)-${work##*.}.zip"
mkdir -p "$report" "$work/src" "$work/test" "$work/light/views" "$work/dark/views"
log_status() {
    printf '%s\n' "$*" | tee -a "$report/result.txt"
}
save_log() {
    # 只保留本次构建日志。遮盖主目录名和临时目录前缀。
    LC_ALL=C sed -E \
      -e 's#/Users/[^/[:space:]]+#/Users/anonymous#g' \
      -e 's#(/private)?/var/folders/[^/]+/[^/]+/[A-Z]/#<temp>/#g' \
      -e 's#(/private)?/tmp/ao-verify\.[^/]+/#<check>/#g' \
      "$work/$1.log" | awk '
        NR <= 160 { print; next }
        { endlines[NR % 60] = $0 }
        END {
            if (NR > 220) print "…"
            for (i = (NR > 220 ? NR - 59 : 161); i <= NR; i++) print endlines[i % 60]
        }'
}

# 把工作进程和报告生成分开。子进程异常退出时，父进程仍保存版本和失败日志。
set +eu
(
    set -eu
    socket_pid=""
    app_pid=""
    stop_child() {
        if [[ -n "$1" ]]; then
            kill "$1" 2>/dev/null || true
            if kill -0 "$1" 2>/dev/null; then
                sleep 0.1
                kill -KILL "$1" 2>/dev/null || true
            fi
            wait "$1" 2>/dev/null || true
        fi
    }
    trap 'set +eu; stop_child "${app_pid:-}"; stop_child "${socket_pid:-}"' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    log_status "AutoSali 0.5.26 · 本机离线验收 · $(TZ=Asia/Shanghai date +%Y-%m-%dT%H:%M:%S) 北京时间"
    log_status "只读取内置历史快照与本机临时服务。不会连接交易所或上传文件。"
    if [[ "$(uname -s)" != Darwin ]]; then
        log_status "当前系统不是 macOS，未运行原生验收。"
        exit 2
    fi
    version="$(sw_vers -productVersion)"
    log_status "macOS $version · $(uname -m)"
    if [[ "${version%%.*}" -lt 14 ]]; then
        log_status "本项目需要 macOS 14 或更高版本。"
        exit 2
    fi
    if [[ -z "${DEVELOPER_DIR:-}" && -d /Applications/Xcode.app/Contents/Developer ]] \
        && [[ "$(xcode-select -p 2>/dev/null || true)" != */Contents/Developer ]]; then
        export DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer
    fi
    if [[ -z "${DEVELOPER_DIR:-}" ]] && ! xcode-select -p >/dev/null 2>&1; then
        log_status "未检测到开发工具。请在本机启用含 Swift 的命令行开发工具或 Xcode。"
        exit 2
    fi
    if ! xcrun --sdk macosx --show-sdk-version > "$work/tools.log" 2>&1 \
        || ! xcrun swift --version >> "$work/tools.log" 2>&1; then
        log_status "macOS SDK 或 Swift 尚不可用，请查看 tools.txt。"
        exit 2
    fi
    printf 'Bash %s\n' "$BASH_VERSION" >> "$work/tools.log"
    if [[ "${DEVELOPER_DIR:-$(xcode-select -p 2>/dev/null || true)}" == */Contents/Developer ]]; then
        xcodebuild -version >> "$work/tools.log" 2>&1 || true
    fi
    log_status "已检测到 macOS SDK $(head -n 1 "$work/tools.log") 和 Swift。"
    if [[ -f SHA256SUMS ]]; then
        if ! shasum -a 256 -c SHA256SUMS > "$work/manifest.log" 2>&1; then
            log_status "验收包文件不完整或已变化。请使用刚解压的原始副本。"
            exit 2
        fi
        log_status "已核对验收包文件 · $(shasum -a 256 SHA256SUMS | cut -c 1-16)"
    fi
    cp -R Package.swift Sources Tests Scripts "$work/src/"
    cd "$work/src"
    resource="$PWD/Sources/AutoSaliCore/Resources/review.json"
    failed=0
    start_socket() {
        local dir="$1" i
        if [[ ! -x "$work/fixture" ]]; then return 1; fi
        if [[ ${#dir} -gt 89 ]]; then
            log_status "临时套接字路径超长，无法检查通信。"
            return 1
        fi
        "$work/fixture" "$dir/control.sock" "$resource" > "$dir/fixture.txt" 2>&1 &
        socket_pid=$!
        for ((i=0; i<60; i++)); do
            if [[ -S "$dir/control.sock" ]]; then return 0; fi
            if ! kill -0 "$socket_pid" 2>/dev/null; then break; fi
            sleep 0.1
        done
        return 1
    }
    finish_socket() {
        local dir="$1" i complete=0
        if [[ -n "$socket_pid" ]]; then
            for ((i=0; i<10; i++)); do
                if ! kill -0 "$socket_pid" 2>/dev/null; then break; fi
                sleep 0.1
            done
            if kill -0 "$socket_pid" 2>/dev/null; then
                stop_child "$socket_pid"
            elif wait "$socket_pid"; then
                complete=1
            fi
        fi
        socket_pid=""
        if [[ "$complete" != 1 || "$(grep -cx SNAPSHOT_OK "$dir/fixture.txt" 2>/dev/null)" != 1 ]]; then
            log_status "待核实 · 本次未完成只读快照交换。"
            return 1
        fi
        log_status "已核对 · 本机临时服务仅收到一次快照请求。"
    }
    log_status "1/4  编译本机只读测试服务"
    if ! xcrun swiftc Scripts/ProbeSocket.swift -o "$work/fixture" > "$work/fixture.log" 2>&1; then
        log_status "临时服务构建失败，继续独立检查其余部分。"
        failed=1
    fi
    log_status "2/4  运行独立 Swift 检查和本机通信测试（与 XCTest 共用五项检查）"
    if start_socket "$work/test"; then
        export AUTOSALI_HOME="$work/test"
    else
        unset AUTOSALI_HOME
        failed=1
    fi
    if swift run AutoSaliCheck > "$work/tests.log" 2>&1 && grep -q '^AUTOSALI_CHECKS_OK$' "$work/tests.log"; then
        log_status "通过 · 独立 Swift 检查 5 项，本次未调用 XCTest。"
    else
        log_status "Swift 独立检查未完成，将继续尝试构建应用。"
        failed=1
    fi
    finish_socket "$work/test" || failed=1
    unset AUTOSALI_HOME
    log_status "3/4  构建原生应用、生成图标并校验本机临时签名"
    if ! bash Scripts/build-mac.sh --verify > "$work/build.log" 2>&1; then
        log_status "构建或签名失败，详细诊断见 build.txt。"
        exit 1
    fi
    apps=("$PWD"/.build/pack.*/AutoSali.app)
    if [[ "${#apps[@]}" != 1 || ! -x "${apps[0]}/Contents/MacOS/AutoSali" ]]; then
        log_status "本次构建未生成唯一的原生应用。"
        exit 1
    fi
    log_status "已核对 · Release 验收程序构建及签名验证通过。"
    log_status "4/4  依次启动浅色、深色验收窗口。请保持窗口可见，等待两个实例依次关闭。"
    # Swift 校验渲染内容。此处核对签名、首个 IHDR 及完整的 IEND，防止空文件或截断图混入。
    png_complete() {
        [[ -f "$1" && ! -L "$1" && -s "$1" ]] &&
            [[ "$(od -An -tx1 -N16 "$1" | tr -d '[:space:]')" == 89504e470d0a1a0a0000000d49484452 ]] &&
            [[ "$(tail -c 12 "$1" | od -An -tx1 | tr -d '[:space:]')" == 0000000049454e44ae426082 ]]
    }
    check_theme() {
        local theme="$1" dir="$work/$1" log="$work/$1.log" deadline status=0 bad=0 size page file
        log_status "正在检查${2}外观。"
        touch "$dir/verify.marker" || return 1
        if ! start_socket "$dir"; then bad=1; fi
        deadline=$((SECONDS + 90))
        AUTOSALI_HOME="$dir" AUTOSALI_CHECK_THEME="$theme" \
            "${apps[0]}/Contents/MacOS/AutoSali" > "$log" 2>&1 &
        app_pid=$!
        while kill -0 "$app_pid" 2>/dev/null && (( SECONDS < deadline )); do sleep 0.2; done
        if kill -0 "$app_pid" 2>/dev/null; then
            stop_child "$app_pid"
            status=124
            log_status "${2}验收窗口超时，已停止该实例。"
        else
            wait "$app_pid" || status=$?
        fi
        app_pid=""
        if ! finish_socket "$dir"; then bad=1; fi
        printf '\n程序退出码 %s\n' "$status" >> "$log"
        if [[ "$bad" != 0 ]]; then
            printf '未通过 · 本机测试服务未能正常完成一次快照交换\n' >> "$log"
        fi
        if [[ "$status" != 0 ]]; then bad=1; fi
        if [[ "$(grep -cx MAC_CHECK_OK "$log")" != 1 ]]; then
            printf '未通过 · 该外观缺少唯一的成功标志\n' >> "$log"
            bad=1
        fi
        for size in 920x640 1240x800; do
            for page in {1..11}; do
                file="$theme-$size-$page.png"
                if ! png_complete "$dir/views/$file"; then
                    printf '未通过 · 图像缺失或不完整 %s\n' "$file" >> "$log"
                    bad=1
                fi
            done
        done
        if [[ "$bad" != 0 ]]; then
            log_status "${2}外观检查未完成，详见 window.txt。"
            return 1
        fi
        log_status "已核对 · ${2}窗口、断线保护及 11 页 × 2 种目标尺寸。"
    }
    check_theme light 浅色 || failed=1
    check_theme dark 深色 || failed=1
    exit "$failed"
)
code=$?

for step in tools fixture tests build; do
    if [[ -f "$work/$step.log" ]]; then
        save_log "$step" > "$report/$step.txt" || code=1
    fi
done
for theme in light dark; do
    if [[ -f "$work/$theme.log" ]]; then
        printf '\n--- %s ---\n' "$theme" >> "$report/window.txt"
        save_log "$theme" >> "$report/window.txt" || code=1
    fi
    for shot in "$work/$theme/views/$theme"-{920x640,1240x800}-{1..11}.png; do
        if [[ -f "$shot" && ! -L "$shot" ]]; then
            if ! mkdir -p "$report/views" || ! cp "$shot" "$report/views/"; then code=1; fi
        fi
    done
done
if [[ "$code" != 0 ]]; then
    # 缩短终端中的诊断，只回显已遮盖个人路径的错误。
    for step in build tests fixture window tools; do
        if [[ -s "$report/$step.txt" ]]; then
            awk '
                tolower($0) ~ /error:|fatal error|未通过|失败 ·|not found for macro|no such module/ && !seen[$0]++ {
                    print substr($0,1,300)
                    if (++n >= 4) exit
                }' "$report/$step.txt"
        fi
    done
fi
if [[ "$code" == 0 ]]; then
    log_status "自动检查完成，窗口图像仍需人工复核。"
else
    log_status "验收未完成，退出码 ${code}。未运行或跳过的步骤均未通过验收。"
fi
log_status "未覆盖真实后台、专户、交易所、通知投递、全屏、键盘和旁白。"
if (cd "$report" && zip -X -q -r "$bundle" . && unzip -tq "$bundle" >/dev/null); then
    printf '\n报告已生成，请检查后只回传以下 ZIP 文件\n%s\n' "$bundle"
    if [[ -t 1 && "$(uname -s)" == Darwin ]]; then open -R "$bundle" 2>/dev/null || true; fi
else
    printf '\n未能压缩报告。原始报告保留在 %s\n' "$report" >&2
    exit 1
fi
# 仅清理本次 mktemp 创建的独立目录，不接触用户的应用或既有构建。
if [[ "$work" == "${TMPDIR%/}"/sali-verify.???????? && -d "$work" && ! -L "$work" ]]; then
    rm -rf -- "$work"
fi
exit "$code"
