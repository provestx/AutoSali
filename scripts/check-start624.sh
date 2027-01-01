#!/bin/bash
# 从隔离的候选检出根目录运行。PYTHON 指向已安装锁定依赖的 Python 3.12。
set -euo pipefail
umask 077
tools="$(cd "$(dirname "$0")" && pwd)"
tmp="$(mktemp -d /tmp/as624.XXXXXXXX)"
trap 'rm -rf "$tmp"' EXIT
unset AUTOSALI_TEST_DSN PYTHONHOME
export AUTOSALI_HOME="$tmp/home" PYTHONPATH="$PWD/src:$PWD/tests" PYTHONDONTWRITEBYTECODE=1
mkdir "$AUTOSALI_HOME"
swift build --package-path macos --target AutoSaliCore -j 3
bin="$(swift build --package-path macos --show-bin-path)"
if [[ -f "$bin/AutoSaliCore.o" && -e "$bin/AutoSaliCore.swiftmodule" ]]; then
  swiftc -parse-as-library -I "$bin" "$tools/Start624.swift" "$bin/AutoSaliCore.o" -o "$tmp/start"
else
  swiftc -parse-as-library -I "$bin/Modules" "$tools/Start624.swift" "$bin"/AutoSaliCore.build/*.swift.o -o "$tmp/start"
fi
export PROBE="$tmp/start"
"${PYTHON:-.venv/bin/python}" - "$tmp" <<'PY'
from pathlib import Path
import sys
# 只在临时副本里用 Swift 确认后生成的原始请求替代手工请求。保留原路由与断言。
s=Path('tests/test_demo_modules.py').read_text()
i=s.index('    control.accept(request)',s.index('def test_start_router_and_frozen_record'))
s=s[:i]+'''    import json, os, subprocess
    payload = dict(choice=option.frozen(m.DEFAULT), label=option.rule.id+" "+option.rule.version,
                   cash=m.CASH in option.sizing, bps=option.rule.targetBps, limit=option.rule.maxPositions)
    mode = "cash" if budget == m.CASH else "default"
    output = subprocess.check_output([os.environ["PROBE"], mat.digest, mode], text=True, input=json.dumps(payload))
    rows = output.strip().splitlines()
    assert rows[:3] == ["selected true", "refresh true", "failed true"]
    wire = json.loads(rows[3])
    assert wire == request
    print(mode, rows[:3], wire["op"], wire["moduleChoice"]["budget"])
    request = wire
''' + s[i:]
(Path(sys.argv[1])/'test_wire.py').write_text(s)
PY
"${PYTHON:-.venv/bin/python}" -m pytest -c pyproject.toml -q -s -p no:cacheprovider --basetemp="$tmp/p" "$tmp/test_wire.py" -k 'router or projection'
