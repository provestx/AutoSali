"""仅限 GitHub 托管发布 runner。旧版真实窗口，隔离的服务进程和合成会话。"""

import ctypes
import importlib.util
import io
import json
import os
import platform
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from autosali import desktop, local
from autosali.control.demo import DemoController
from autosali.control.server import Control
from autosali.settings import Rejected

ROOT = Path.cwd()
PYTHON = ROOT / ".venv/bin/python"
PREFIX = [str(PYTHON), "-IB", str(Path(__file__).resolve()), "--fixture"]
ROLE = ["-I", "-m", "autosali.local"]
WORKFLOW = r"provestx/autosali/\.github/workflows/mac\.yml@refs/heads/publish/arm64-\d+"
ENV = ("GITHUB_ACTIONS", "RUNNER_ENVIRONMENT", "GITHUB_WORKFLOW_REF")
MANAGER = """
import AppKit
import CoreGraphics
let args = CommandLine.arguments
let apps = NSRunningApplication.runningApplications(withBundleIdentifier: "local.autosali.manager")
guard apps.count <= 1 else { exit(2) }
if args.count == 1 {
    print(apps.first?.processIdentifier ?? 0)
} else {
    guard let pid = Int32(args[1]) else { exit(3) }
    if args.count == 2 {
        let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements],
                                                  kCGNullWindowID) as? [[String: Any]] ?? []
        let visible = windows.contains { w in
            guard (w[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value == pid,
                  (w[kCGWindowLayer as String] as? NSNumber)?.intValue == 0,
                  let bounds = w[kCGWindowBounds as String] as? [String:Any]
            else { return false }
            return ((bounds["Width"] as? NSNumber)?.intValue ?? 0) >= 320 &&
                ((bounds["Height"] as? NSNumber)?.intValue ?? 0) >= 240
        }
        print(visible ? 1 : 0)
    } else if let app = apps.first, app.processIdentifier == pid {
        print(app.terminate() ? 1 : 0)
    } else {
        print(0)
    }
}
"""


def check(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def guard():
    check(
        sys.platform == "darwin"
        and platform.machine() == "arm64"
        and os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and re.fullmatch(WORKFLOW, os.environ.get("GITHUB_WORKFLOW_REF", "").lower())
        and re.match(r"^/private/tmp/as610\.[A-Za-z0-9]+/", str(ROOT))
        and ROOT.name == "AutoSali-0.6.9"
        and Path(sys.prefix) == ROOT / ".venv"
        and local.VERSION == "0.6.9"
        and sys.flags.isolated
        and sys.dont_write_bytecode,
        "仅允许指定发布工作流中的 0.6.9 隔离环境",
    )


def app_path():
    build = ROOT / "macos/.build"
    stamp = json.loads((build / "desktop.json").read_bytes())
    check(re.fullmatch(r"pack\.[A-Za-z0-9]+", stamp["folder"]), "旧版界面缓存目录")
    app = build / stamp["folder"] / "AutoSali.app"
    check(
        app.resolve() == app
        and stamp["arch"] == "arm64"
        and stamp["version"] == "0.6.9"
        and desktop.app_hash(app) == stamp["hash"],
        "旧版界面不符",
    )
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", app], check=True, timeout=20)
    return app


def until(test, reason, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if result := test():
            return result
        time.sleep(0.1)
    raise RuntimeError(reason)


def simulation():
    # 使用原版状态投影和退出条件，不建立数据库或加载专户。
    demo = DemoController.__new__(DemoController)
    demo.conn = SimpleNamespace(execute=lambda *_: ())
    demo.closed, demo.pending, demo.busy = False, None, None
    demo.revision = uuid4().hex
    demo.view = {
        "source": "local",
        "configured": True,
        "state": "running",
        "verified": False,
        "canStart": False,
        "pending": False,
        "hasPosition": False,
        "finishing": False,
        "sessionId": uuid4().hex,
        "observedAt": int(time.time() * 1000),
    }
    control = Control.__new__(Control)
    control.demo = demo
    control.account = control.task = None
    control.lease = SimpleNamespace(heartbeat=lambda: None)
    control.managed, control.stopping, control.reopenable = True, False, False
    data = json.loads((ROOT / "macos/Sources/AutoSaliCore/Resources/review.json").read_bytes())
    check(data["orderAccess"] is False and data["mode"] == "offline", "快照须离线")
    data.update(account=None, accountRequested=False, accountVerified=False)
    return control, data


def control_child(home):
    parent = os.getppid()
    control, data = simulation()
    path = home / "control.sock"
    limit = time.monotonic() + 360
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        path.chmod(0o600)
        listener.listen(12)
        listener.settimeout(1)
        while not control.stopping:
            check(parent == os.getppid() and time.monotonic() < limit, "夹具持锁进程超时或退出")
            try:
                peer, _ = listener.accept()
            except TimeoutError:
                continue
            with peer:
                peer.settimeout(6)
                with peer.makefile("rb") as stream:
                    raw = stream.readline(2048)
                if not raw:
                    # 存活探针只连接并关闭。Darwin 在对端关闭后查询 PID 会报 ENOTCONN。
                    with (home / "events").open("a") as log:
                        print("empty-probe", file=log)
                    continue
                check(raw.endswith(b"\n"), "不完整的管理请求")
                pid = peer.getsockopt(0, 2)  # Darwin LOCAL_PEERPID
                req = json.loads(raw)
                if (home / "synthetic-end").exists():
                    control.demo.view.update(state="ended")
                allowed = True
                if req == {"op": "snapshot"}:
                    reply = {"data": {**data, "demo": control.demo.snapshot()}}
                elif req == {"op": "updateStatus"} or (
                    req == {"op": "stopLocal", "confirmed": True} and pid == parent
                ):
                    try:
                        reply = control.handle(req)
                    except Rejected:
                        check(
                            req["op"] == "stopLocal" and not control.demo.can_restart(),
                            "状态拒绝异常",
                        )
                        reply, allowed = {}, False
                else:
                    raise RuntimeError("检测到非只读或非原持锁进程请求")
                try:
                    peer.sendall(
                        json.dumps({"ok": allowed, **reply}, ensure_ascii=False).encode() + b"\n"
                    )
                except (BrokenPipeError, ConnectionResetError):
                    continue
                with (home / "events").open("a") as log:
                    print(req["op"], pid, int(allowed), file=log)
    path.unlink()


def owner(home):
    app = app_path()
    with local.exclusive(home, "service.lock"):
        service = subprocess.Popen([*PREFIX, *ROLE, "child", "public"])
        first = None
        try:
            until(lambda: local.connected(home), "原控制进程未就绪")
            token = str(uuid4())
            ready = home / "run" / ("window-" + token)
            first = subprocess.Popen(
                [app / "Contents/MacOS/AutoSali", "--autosali-window=" + token],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            until(lambda: ready.exists() and ready.read_bytes() == b"ready", "原窗无回执", 60)
            (home / "owned").write_text(f"{service.pid} {first.pid}")
            try:
                desktop.wait_for_window(home, first, [service], ready=ready)
            except Rejected as exc:
                if not (
                    str(exc) == "未能正常打开 AutoSali 窗口"
                    and first.returncode in (-signal.SIGTERM, -signal.SIGKILL)
                    and (home / f"signal-{first.pid}-{-first.returncode}").exists()
                    and (home / "synthetic-end").exists()
                    and service.returncode == 0
                ):
                    raise
            else:
                check(first.returncode == 0 and service.returncode == 0, "原窗或原服务退出异常")
            (home / "original-exit").write_text(str(first.returncode))
        finally:
            for child in (first, service):
                if child is not None and child.poll() is None:
                    child.terminate()
                    child.wait(timeout=10)


def attach(script, owner_pid, service_pid):
    spec = importlib.util.spec_from_file_location("reopen069", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    run = module.run
    tails = {owner_pid: ["desktop"], service_pid: ["child", "public"]}
    verified = set()

    def fixture_output(args, **kwargs):
        # 仅验收脚本比对本夹具的完整命令行，生产入口不接受其他前缀。
        text = run(args, **kwargs)
        if args[0] != "/bin/ps":
            return text
        target = int(args[args.index("-p") + 1])
        check(target in tails, "控制或持锁进程不同")
        uid, parent, command = text.split(None, 2)
        tail = [*ROLE, *tails[target]]
        check(command == " ".join([*PREFIX, *tail]), "测试进程命令不匹配")
        if target == service_pid:
            check(int(parent) == owner_pid, "服务父进程异常")
        verified.add(target)
        return " ".join([uid, parent, str(PYTHON), *tail])

    result = io.StringIO()
    with (
        patch.object(module, "run", fixture_output),
        patch.object(sys, "argv", [str(script)]),
        redirect_stdout(result),
    ):
        status = module.main()
    match = re.fullmatch(r"已接回原版窗口，PID (\d+)", result.getvalue().strip())
    check(status == 0 and match and verified == set(tails), "接回入口失败")
    return int(match[1])


def exercise(script, folder):
    home = local.private(folder / ".autosali")
    local.private(home / "run")
    source, tool = folder / "window.swift", folder / "window"
    source.write_text(MANAGER)
    subprocess.run(["/usr/bin/xcrun", "swiftc", source, "-o", tool], check=True, timeout=120)
    executable = app_path() / "Contents/MacOS/AutoSali"

    def manager(*args):
        return int(subprocess.check_output([tool, *map(str, args)], timeout=10))

    def events():
        return (home / "events").read_text().splitlines()

    def reads(pid):
        return events().count(f"snapshot {pid} 1")

    pidpath = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidpath
    pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    pidpath.restype = ctypes.c_int

    def same_process(pid):
        buffer = ctypes.create_string_buffer(4096)
        if pidpath(pid, buffer, len(buffer)) <= 0:
            return False
        binary = Path(os.fsdecode(buffer.value))
        check(binary.resolve() == executable and reads(pid) > 0, "进程路径或本轮快照来源不同")
        return True

    def close_fixture(pid):
        check(pid > 1 and same_process(pid), "无法确认本次窗口所属进程")
        until(lambda: manager(pid) == 1, "未看到本轮 PID 的实际管理窗口", 15)
        if not manager(pid, "quit"):
            print(f"AppKit 未接受窗口 {pid} 的正常退出请求", flush=True)
        for attempt in (None, signal.SIGTERM, signal.SIGKILL):
            if attempt is not None:
                if not same_process(pid):
                    break
                (home / f"signal-{pid}-{int(attempt)}").touch()
                print(f"模拟窗口异常退出 pid={pid} signal={attempt.name}", flush=True)
                os.kill(pid, attempt)
            for _ in range(40):
                if not same_process(pid):
                    return attempt.name if attempt else "AppKit"
                time.sleep(0.1)
        check(not same_process(pid), "专属验收窗口仍在运行")
        return "exit-after-request"

    check(manager() == 0, "已有管理应用，停止验收")
    guard_process = subprocess.Popen([*PREFIX, *ROLE, "desktop"])
    recovered = None
    try:
        until(
            lambda: (home / "owned").exists() and (home / "owned").stat().st_size, "原窗未就绪", 90
        )
        service, first = map(int, (home / "owned").read_text().split())
        until(lambda: reads(first), "原窗快照未确认")
        first_mode = close_fixture(first)
        blocked = f"stopLocal {guard_process.pid} 0"
        until(lambda: blocked in events() and manager() == 0, "原窗口退出后未继续守护")
        endpoint = (home / "control.sock").stat()
        lock = (home / "service.lock").stat()
        recovered = attach(script, guard_process.pid, service)
        check(recovered != first and manager() == recovered, "未找到唯一的接回窗口")
        initial_count = until(lambda: reads(recovered), "接回窗未发出快照读取")
        check(
            attach(script, guard_process.pid, service) == recovered and manager() == recovered,
            "第二次未复用原窗",
        )
        until(lambda: reads(recovered) > initial_count, "第二次接回后未继续读取快照")
        check(
            guard_process.poll() is None
            and os.path.samestat(endpoint, (home / "control.sock").stat())
            and os.path.samestat(lock, (home / "service.lock").stat())
            and blocked in events()
            and not (home / "synthetic-end").exists(),
            "原锁或控制服务被替换",
        )
        probes = events().count("empty-probe")
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(3)
            client.connect(str(home / "control.sock"))
            check(client.getsockopt(0, 2) == service, "原服务进程改变")
        until(lambda: events().count("empty-probe") > probes, "原服务未处理只连接探针")
        count = reads(recovered)
        (home / "synthetic-end").touch()
        check(guard_process.wait(timeout=25) == 0, "合成结束后旧后台未正常退出")
        check(f"stopLocal {guard_process.pid} 1" in events(), "旧后台没有正常停止记录")
        recovered_mode = close_fixture(recovered)
        until(lambda: manager() == 0, "验收窗口未退出")
        recovered_pid = recovered
        recovered = None
        with local.exclusive(home, "service.lock"):
            check(not (home / "control.sock").exists(), "控制通道未释放")
        print(
            json.dumps(
                {
                    "fixture": "0.6.9-active-flat",
                    "argv": "verified-fixture-prefix",
                    "nonReadCommandsExceptOwnerStop": 0,
                    "owner": guard_process.pid,
                    "service": service,
                    "original": first,
                    "originalClose": first_mode,
                    "originalCode": int((home / "original-exit").read_text()),
                    "reopened": recovered_pid,
                    "reopenedClose": recovered_mode,
                    "reused": True,
                    "snapshotReads": count,
                    "stopRefusals": events().count(blocked),
                    "emptyProbeHandled": True,
                    "idleExit": True,
                }
            ),
            flush=True,
        )
    finally:
        if guard_process.poll() is None:
            (home / "synthetic-end").touch(exist_ok=True)
            try:
                guard_process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                guard_process.terminate()
                guard_process.wait(timeout=10)
        # 接回中途失败时只清理经过专用目录快照对端和精确可执行路径双重识别的进程。
        remaining = manager()
        if remaining and (home / "events").exists() and reads(remaining):
            close_fixture(remaining)
            until(lambda: manager() == 0, "验收进程未退出")


def main():
    guard()
    os.umask(0o077)
    if sys.argv[1:2] == ["--fixture"]:
        home = Path(os.environ["HOME"]) / ".autosali"
        check(
            re.fullmatch(r"/private/tmp/as069\.[a-z0-9_]+/\.autosali", str(home))
            and local.directory() == home
            and home.resolve() == home,
            "测试目录不符",
        )
        if sys.argv[2:] == [*ROLE, "desktop"]:
            return owner(home)
        check(sys.argv[2:] == [*ROLE, "child", "public"], "测试角色错误")
        return control_child(home)
    check(len(sys.argv) == 2, "请提供正式接回入口文件路径")
    script = Path(sys.argv[1])
    check(script.is_absolute() and script.is_file() and not script.is_symlink(), "接回入口无效")
    with tempfile.TemporaryDirectory(prefix="as069.", dir="/private/tmp") as tmp:
        data = str(Path(tmp) / ".autosali")
        env = {key: os.environ[key] for key in ENV}
        env.update(
            HOME=tmp,
            TMPDIR=tmp,
            AUTOSALI_HOME=data,
            AUTOOKX_HOME=data,
            PATH="/usr/bin:/bin:/usr/sbin:/sbin",
            LANG="en_US.UTF-8",
        )
        with patch.dict(os.environ, env, clear=True):
            exercise(script, Path(tmp))


if __name__ == "__main__":
    main()
