"""仅测报告脚本的进程边界和故障路径，不作为 SwiftUI 实机证据。"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

import pytest

SERVER = """
import os, socket, sys
from pathlib import Path
path = Path(sys.argv[1])
with socket.socket(socket.AF_UNIX) as listener:
    listener.bind(str(path))
    listener.listen(1)
    peer, _ = listener.accept()
    with peer:
        assert peer.recv(64) == b"snapshot"
        peer.sendall(b"read-only")
if path.parent.name != os.environ["FAULT"] or os.environ["MODE"] != "socket":
    print("SNAPSHOT_OK")
"""

CLIENT = """
import base64, os, socket, sys
from pathlib import Path
home = Path(os.environ["AUTOSALI_HOME"])
with socket.socket(socket.AF_UNIX) as client:
    client.connect(str(home / "control.sock"))
    client.sendall(b"snapshot")
    assert client.recv(64) == b"read-only"
if sys.argv[1:] == ["run", "AutoSaliCheck"]:
    assert home.name == "test"
    print("AUTOSALI_CHECKS_OK")
    sys.exit(0)
theme = os.environ["AUTOSALI_CHECK_THEME"]
assert home.name == theme and (home / "verify.marker").exists()
print("started", theme)
mode = os.environ["MODE"] if os.environ["FAULT"] == theme else ""
png = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42Y"
    "AAAAASUVORK5CYII="
)
for size in ("920x640", "1240x800"):
    for n in range(1, 12):
        image = home / "views" / f"{theme}-{size}-{n}.png"
        if size == "1240x800" and n == 11:
            if mode == "missing":
                image = home / "views" / f"{theme}-other.png"
            if mode == "truncated":
                png = png[:-8]
        image.write_bytes(png)
if mode != "marker":
    print("MAC_CHECK_OK")
if mode == "exit":
    sys.exit(9)
"""


@pytest.mark.parametrize(
    ("fault", "mode"),
    [
        ("", ""),
        ("light", "exit"),
        ("dark", "marker"),
        ("light", "socket"),
        ("dark", "missing"),
        ("light", "truncated"),
    ],
)
def test_two_independent_appearances(tmp_path, fault, mode):
    source = Path(__file__).resolve().parents[1] / "macos"
    for folder in ("Scripts", "Tests", "Sources", "mock"):
        (tmp_path / folder).mkdir()
    (tmp_path / "Package.swift").touch()
    shutil.copy(source / "Scripts/verify.sh", tmp_path / "Scripts")
    (tmp_path / "Scripts/build-mac.sh").write_text(
        """
set -eu
mkdir -p .build/pack.test/AutoSali.app/Contents/MacOS
cp "$TOOLS/swift" .build/pack.test/AutoSali.app/Contents/MacOS/AutoSali
echo build >> "$TOOLS/count"
"""
    )
    helpers = tmp_path / "mock"
    commands = {
        "uname": "echo Darwin",
        "sw_vers": "echo 15.0",
        "xcrun": 'case "$1" in --sdk|swift) echo mock ;; swiftc) cp "$TOOLS/server" "$4";; esac',
        "swift": CLIENT,
        "server": SERVER,
    }
    for name, body in commands.items():
        path = helpers / name
        # 内核按空格分割 shebang。通过 PATH 定位当前含空格目录下的解释器。
        program = "/usr/bin/env python3" if name in ("swift", "server") else "/bin/bash"
        path.write_text(f"#!{program}\n{body}\n")
        path.chmod(0o700)
    # 保持 Unix 套接字路径较短，即使 pytest 的用例目录名很长。
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="sali-test.") as short:
        result = subprocess.run(
            ["bash", "Scripts/verify.sh"],
            cwd=tmp_path,
            env={
                "PATH": f"{helpers}:{Path(sys.executable).parent}:{os.environ['PATH']}",
                "TOOLS": str(helpers),
                "DEVELOPER_DIR": "/Library/Developer/CommandLineTools",
                "TMPDIR": short,
                "HOME": str(tmp_path),
                "FAULT": fault,
                "MODE": mode,
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=25,
        )
        assert not list(Path(short).glob("sali-verify.*"))
    assert result.returncode == int(bool(mode)), result.stdout + result.stderr
    assert (helpers / "count").read_text() == "build\n"
    (report,) = tmp_path.glob("AutoSali-report-*.zip")
    with ZipFile(report) as files:
        assert files.testzip() is None
        log = files.read("window.txt").decode()
        assert log.index("started light") < log.index("started dark")
        assert "0.5.27 · 本机离线验收" in files.read("result.txt").decode()
        photos = [p for p in files.namelist() if p.endswith(".png")]
        assert len(photos) == (43 if mode == "missing" else 44)
        assert "views/dark-920x640-1.png" in photos
        assert "views/light-920x640-1.png" in photos
        assert not any("other" in p for p in photos)
        if mode == "exit":
            assert "程序退出码 9" in log
        if mode in ("truncated", "missing"):
            assert f"{fault}-1240x800-11.png" in log
