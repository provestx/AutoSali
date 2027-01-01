#!/bin/bash
set -euo pipefail
umask 077
test "$(uname -sm)" = "Darwin arm64"
unset AUTOSALI_TEST_DSN PYTHONHOME PYTHONPATH VIRTUAL_ENV UV_PROJECT_ENVIRONMENT
runner="$(cd "$(dirname "$0")" && pwd)/accept622.py"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
git init -q "$tmp/host"
cd "$tmp/host"
git fetch --quiet --no-tags --depth=1 https://github.com/provestx/AutoSali.git 5d6ecb6f243c3f03f6b6f04db86fff345f7899ac 1efcde0e1a4a3d391e18557263dd7eee98bc365c
git checkout -q --detach 5d6ecb6f243c3f03f6b6f04db86fff345f7899ac
mkdir "$tmp/base"
git archive 1efcde0e1a4a3d391e18557263dd7eee98bc365c src | tar -xf - -C "$tmp/base"
test "$(git rev-parse HEAD)" = 5d6ecb6f243c3f03f6b6f04db86fff345f7899ac
test -z "$(git status --porcelain)"
uv sync --locked --python 3.12 --extra local --extra research
export PYTHONPATH="$PWD/src"
.venv/bin/python -u "$runner"
swift test --package-path macos -j 3 --filter 'DemoModulesTests|ModelDisplayTests|DemoSessionTests|DemoDayTests'
export AUTOSALI_MODE_LINK="$tmp/mode-link"
swiftc -parse-as-library -I macos/.build/debug/Modules scripts/ModeLink.swift macos/.build/debug/AutoSaliCore.build/*.swift.o -o "$AUTOSALI_MODE_LINK"
.venv/bin/python - tests/test_{demo_modules,component_publication,flow_source,flow_checkpoint,demo_session_journal,demo_exit_safety,mode_release,mode_link}.py <<'PYTEST'
import pgserver, tempfile, os, psycopg,sys,subprocess
path=tempfile.mkdtemp(prefix="aspg_",dir="/tmp")
pg=pgserver.get_server(path)
with psycopg.connect(pg.get_uri(),autocommit=True) as c:
 c.execute("CREATE DATABASE autosali_test")
os.environ["AUTOSALI_TEST_DSN"]=pg.get_uri("autosali_test")
sys.exit(subprocess.call([sys.executable,'-m','pytest','-q',*sys.argv[1:]]))
PYTEST
for src in "$tmp/base/src" "$PWD/src"; do
 PYTHONPATH="$src" .venv/bin/python scripts/check_mode_matrix.py | grep -F "24 8747b5aa682422be91ec9a67751d856d64fe1d5ca0380a83ddfa6beac668053f"
done
(
  cd macos
  bash Scripts/build-mac.sh --prepare
  app=(.build/pack.*/AutoSali.app)
  test "${#app[@]}" = 1
  codesign --verify --strict "${app[0]}"
  test "$(lipo -archs "${app[0]}/Contents/MacOS/AutoSali")" = arm64
  test "$(plutil -extract CFBundleVersion raw "${app[0]}/Contents/Info.plist")" = 58
  test "$(plutil -extract CFBundleShortVersionString raw "${app[0]}/Contents/Info.plist")" = 0.6.22
)
.venv/bin/python scripts/package_release.py
echo '4c47173d5291d687586e9fe3f21956529ec7eb0c4acc9fad73b0047456185b16  dist/AutoSali-0.6.22.zip' | shasum -a 256 -c -
