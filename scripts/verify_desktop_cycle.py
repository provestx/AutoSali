"""仅在发布 runner 上验证真实 SwiftUI 窗口与合成守护服务的生命周期，不连接交易所。"""

import json
import os
import platform
import plistlib
import re
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from autosali import desktop
from autosali.control.demo import DemoController
from autosali.control.server import Control
from autosali.local import VERSION, exclusive
from autosali.settings import Rejected

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = "provestx/AutoSali/.github/workflows/mac.yml@refs/heads/publish/arm64-0610"
QUIT = """
import AppKit
let args = CommandLine.arguments
guard args.count == 3, let pid = Int32(args[1]),
      let app = NSRunningApplication(processIdentifier: pid),
      app.bundleIdentifier == "local.autosali.manager",
      app.executableURL?.resolvingSymlinksInPath().path == args[2],
      app.terminate() else { exit(1) }
"""


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def runner():
    env = os.environ
    check(
        sys.platform == "darwin"
        and platform.machine() == "arm64"
        and env.get("GITHUB_ACTIONS") == "true"
        and env.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and env.get("GITHUB_WORKFLOW_REF", "").lower() == WORKFLOW.lower()
        and Path.cwd() == ROOT
        and re.match(r"^/private/tmp/as610src\.[A-Za-z0-9]+(?:/|$)", str(ROOT)),
        "仅允许指定发布工作流的隔离 Apple 芯片 runner",
    )
    check(len(sys.argv) == 2, "请提供唯一的本次构建 app 路径")
    app = Path(sys.argv[1]).absolute()
    check(
        app == app.resolve()
        and app.parent.parent == ROOT / "macos/.build"
        and app.parent.name.startswith("pack.")
        and app.name == "AutoSali.app",
        "不得使用外部应用",
    )
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    check(
        info["CFBundleIdentifier"] == "local.autosali.manager"
        and info["CFBundleShortVersionString"] == VERSION,
        "应用标识或版本不同",
    )
    return app


def until(predicate, message, timeout=20):
    end = time.monotonic() + timeout
    while not predicate():
        check(time.monotonic() < end, message)
        time.sleep(0.1)


class Fixture(Control):
    """保留真实窗口校验、状态和停止分支。没有数据库、私钥或下单入口。"""

    def __init__(self, home):
        self.archive = home / "history"
        self.instance = str(uuid4())
        self.window = "desktop"
        self.managed, self.stopping, self.reopenable = True, False, False
        self.task = self.account = None
        self.lease = SimpleNamespace(heartbeat=lambda: None)
        self.demo = self
        self.state = "active-flat"
        self.blocked = []
        self.accepted = set()
        self.stale = set()
        self.previous = None
        self.snapshot = json.loads(
            (ROOT / "macos/Sources/AutoSaliCore/Resources/review.json").read_bytes()
        )
        check(self.snapshot["orderAccess"] is False and self.snapshot["mode"] == "offline", "快照")

    def can_restart(self):
        # 分别只让一种条件成立，避免所有保留用例都靠“运行中”短路。
        probe = SimpleNamespace(
            closed=False,
            pending=None,
            busy=None,
            view={
                "state": "running" if self.state == "active-flat" else "idle",
                "hasPosition": self.state == "holding",
                "pending": self.state == "pending",
            },
            conn=SimpleNamespace(execute=lambda *_: ()),  # 隔离的空检查点
        )
        allowed = DemoController.can_restart(probe)
        if not allowed:
            self.blocked.append(self.state)
        return allowed

    def poll(self):
        return 0 if self.stopping else None

    def respond(self, peer, request):
        token = request.get("_window")
        self.window_request(request, peer)
        if request == {"op": "snapshot"}:
            # 更新器的本地 connected() 只读探测不带令牌，不能计作 SwiftUI 回执。
            if token is None:
                return {"data": self.snapshot}
            # 在真窗口的同一条连接上只重放旧身份校验，不分派写命令。
            if self.previous and token != self.previous:
                try:
                    self.window_request({"op": "fixtureWrite", "_window": self.previous}, peer)
                except Rejected:
                    self.stale.add(token)
                else:
                    raise RuntimeError("旧窗口身份未被拒绝")
            self.accepted.add(token)
            return {"data": self.snapshot}
        if request == {"op": "updateStatus"} or request == {
            "op": "stopLocal",
            "instance": self.instance,
            "confirmed": True,
        }:
            return super().handle(request)
        raise RuntimeError("收到验证范围外的命令")


class Handler(socketserver.StreamRequestHandler):
    timeout = 5

    def handle(self):
        try:
            line = self.rfile.readline(8193)
            if not line.endswith(b"\n"):
                return  # 崩溃可能在请求写完之前发生，不执行残缺报文。
            data = self.server.fixture.respond(self.request, json.loads(line))
            reply = {"ok": True, **data}
        except ConnectionResetError:
            return
        except Rejected:
            reply = {"ok": False, "rejected": "window-or-stop"}
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            self.server.errors.append(str(exc))
            reply = {"ok": False}
        try:
            self.wfile.write(json.dumps(reply, ensure_ascii=False).encode() + b"\n")
        except (BrokenPipeError, ConnectionResetError):
            pass  # SIGKILL 可与正在写出的只读回包相交。


def cycles(home, app, quit_tool):
    fixture = Fixture(home)
    children = {}
    opener = desktop.open_manager
    digest = desktop.app_hash(app)

    def verify(candidate):
        check(candidate == app and desktop.app_hash(candidate) == digest, "管理应用变化")
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", app], check=True, timeout=20)

    def tracked(candidate, token):
        process = opener(candidate, token)
        children[token] = process
        return process

    def click():
        with desktop.launch_slot(home, "desktop", timeout=5) as status:
            check(status is desktop.REATTACHED, "未通过原守护进程接回")

    with ExitStack() as stack:
        stack.enter_context(exclusive(home, "service.lock"))
        server = stack.enter_context(
            socketserver.UnixStreamServer(str(home / "control.sock"), Handler)
        )
        (home / "control.sock").chmod(0o600)
        server.fixture, server.errors = fixture, []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        stack.enter_context(patch.object(desktop, "check_manager", verify))
        stack.enter_context(patch.object(desktop, "open_manager", tracked))
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=3))
        reader, writer = socket.socketpair()
        stack.enter_context(reader)
        stack.enter_context(writer)
        reader.settimeout(85)
        owner = pool.submit(desktop.show, home, app, [fixture], channel=writer)
        record = home / "run/current-window.json"
        try:
            check(reader.recv(1) == b"1", "首窗未确认")
            cases = [
                (s, crash) for s in ("active-flat", "holding", "pending") for crash in (False, True)
            ]
            cases.append(("idle", False))
            for index, (state, crash) in enumerate(cases):
                if index:
                    # 两个请求同时到达，原守护只能开一个新窗口，第二个须收到聚焦回执。
                    requests = [pool.submit(click) for _ in range(2)]
                    for future in requests:
                        future.result(timeout=72)
                data = json.loads(record.read_bytes())
                token = data["token"]
                child = children[token]
                check(
                    len(children) == index + 1
                    and child.poll() is None
                    and data == {"instance": fixture.instance, "pid": child.pid, "token": token},
                    "窗口、守护实例或进程数量不符",
                )
                until(
                    lambda token=token: token in fixture.accepted,
                    "未通过 SwiftUI 对端 PID 和快照请求校验",
                )
                check(not index or token in fixture.stale, "未观察到旧身份拒绝")
                click()
                check(json.loads(record.read_bytes()) == data, "同窗激活替换了进程")
                answer = desktop.exchange(
                    home / "control.sock", {"op": "fixtureWrite", "_window": token}
                )
                check(answer.get("rejected") == "window-or-stop", "借用令牌的其他 PID 未被拒绝")
                fixture.state = state
                blocked = len(fixture.blocked)
                check(child.poll() is None and not owner.done(), "窗口或服务提前退出")
                if crash:
                    child.kill()  # 仅持有本次真实 opener 返回并经内核 PID 复核的 Popen。
                else:
                    subprocess.run(
                        [quit_tool, str(child.pid), app / "Contents/MacOS/AutoSali"],
                        check=True,
                        timeout=10,
                    )
                check(
                    child.wait(timeout=20) == (-signal.SIGKILL if crash else 0), "窗口退出状态异常"
                )
                if state == "idle":
                    owner.result(timeout=12)
                    check(fixture.stopping and not record.exists(), "空闲未退出")
                else:
                    until(
                        lambda blocked=blocked: len(fixture.blocked) > blocked,
                        "未观察到原服务拒绝停止",
                    )
                    live = desktop.service_request(home, {"op": "updateStatus"})
                    check(
                        not owner.done()
                        and live["instance"] == fixture.instance
                        and not live["stopping"]
                        and not record.exists(),
                        "守护未保留或旧身份未清除",
                    )
                check(not server.errors, f"私有通道异常 {server.errors}")
                fixture.previous = token
                print(
                    json.dumps(
                        {
                            "state": state,
                            "crash": crash,
                            "pid": child.pid,
                            "stopped": fixture.stopping,
                            "pidVerified": token in fixture.accepted,
                            "doubleClick": bool(index),
                            "staleRejected": token in fixture.stale if index else None,
                            "focusConfirmed": True,
                        }
                    ),
                    flush=True,
                )
        finally:
            fixture.stopping = True
            for token, child in list(children.items()):
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        if token not in fixture.accepted:
                            raise
                        child.kill()
                        child.wait(timeout=10)
    print("真实 SwiftUI 窗口 7 次，重开 6 次。合成服务和离线快照，未连接交易所。")


def main():
    app = runner()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="ascycle.", dir="/private/tmp") as tmp:
        home = Path(tmp)
        env = {
            "HOME": tmp,
            "AUTOSALI_HOME": tmp,
            "AUTOOKX_HOME": tmp,
            "TMPDIR": tmp,
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8",
        }
        with patch.dict(os.environ, env, clear=True):
            check(desktop.directory() == home, "验证目录不符")
            source, tool = home / "quit.swift", home / "quit"
            source.write_text(QUIT)
            subprocess.run(
                ["/usr/bin/xcrun", "swiftc", source, "-o", tool], check=True, timeout=120
            )
            cycles(home, app, tool)


if __name__ == "__main__":
    main()
