#!/bin/bash
# AutoSali · 在 Mac 上构建、临时签名、启动和留证。只在本机生成报告，不上传。
set -eu
set -o pipefail
umask 077
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
cd "$(dirname "$0")"
root="$PWD"
# 仅传入构建需要的路径，不继承交易、数据库、邮件或代理配置。
exec /usr/bin/env -i PATH="$PATH" HOME="$HOME" TMPDIR="${TMPDIR:-/tmp}" \
    LANG=en_US.UTF-8 DEVELOPER_DIR="${DEVELOPER_DIR:-}" /bin/bash "$root/Scripts/verify.sh"
