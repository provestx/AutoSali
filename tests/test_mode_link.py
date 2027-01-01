"""真实 Swift 客户端与管理 socket，隔离临时目录，仅替代签名来源和会话状态。"""

import asyncio
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_mode_release import T, signed_fixture

from autosali.control import mode_parts, server
from autosali.strategies.contract import encode


@pytest.mark.asyncio
async def test_client_link(monkeypatch):
    exe = os.getenv("AUTOSALI_MODE_LINK")
    if not exe:
        pytest.skip("先编译独立 Swift 联调程序")
    publish, *_ = signed_fixture(monkeypatch)
    publish(1, [])
    monkeypatch.setattr(mode_parts, "now_ms", lambda: T - 1000)
    with TemporaryDirectory(dir="/tmp", prefix="mode-link-") as home:
        monkeypatch.setenv("AUTOSALI_HOME", home)
        monkeypatch.delenv("AUTOOKX_HOME", raising=False)
        root = Path(home)
        control = server.Control.__new__(server.Control)
        control.archive = root / "archive"
        control.managed = True
        control.account = None
        control.stopping = False
        control.demo = SimpleNamespace(can_restart=lambda: True, revision="revision")
        control.lease = SimpleNamespace(heartbeat=lambda: None)
        control.window = control.instance = "isolated"
        token = str(uuid4())
        sock = root / "control.sock"
        listener = await asyncio.start_unix_server(control.client, path=sock)
        sock.chmod(0o600)
        async with listener:
            proc = await asyncio.create_subprocess_exec(
                exe, "--autosali-window=" + token, stdin=-1, stdout=-1, stderr=-1
            )
            (root / "run").mkdir()
            (root / "run/current-window.json").write_bytes(
                encode({"instance": control.instance, "pid": proc.pid, "token": token})
            )
            out, err = await asyncio.wait_for(proc.communicate(b"ready\n"), 20)
            assert proc.returncode == 0, err.decode()[:500]
            assert "回退完成" in out.decode()
