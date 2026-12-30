"""独立的本机启动器。真实文件锁和两条私有套接字，不启动 Mac 界面、数据库或账户。"""

import json
import os
import socket
import socketserver
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace

import pytest

from autosali import desktop, local
from autosali.control.server import Control
from autosali.settings import Rejected


class Process:
    def __init__(self):
        self.pid = os.getpid()
        self.exited = Event()

    def terminate(self):
        self.exited.set()

    def poll(self):
        return 0 if self.exited.is_set() else None

    def wait(self, timeout=None):
        assert self.exited.wait(timeout or 5), "后台未按预期退出"
        return 0


class Launcher:
    def __init__(self, home):
        self.home = home
        self.app = home / "AutoSali.app"
        self.primary, self.aux = Process(), Process()
        self.windows = []
        self.activated = []
        self.attempts = []
        self.status = {}
        self.ended = Event()
        self.blocked = Event()
        self.hold_reply = False
        self.delayed = Event()
        self.release_reply = Event()
        self.fail_open = False
        self.errors = []
        self.thread = Thread(target=self.run, daemon=True)
        self.control = object.__new__(Control)
        self.control.archive = home / "history"
        self.control.managed = True
        self.control.window = "desktop"
        self.control.instance = "a" * 32
        self.control.lease = SimpleNamespace(heartbeat=lambda: None)
        self.control.demo = SimpleNamespace(can_restart=self.ended.is_set)
        self.control.account = self.control.task = None
        self.control.reopenable = self.control.stopping = False

    def run(self):
        try:
            with local.exclusive(self.home, "service.lock"):
                desktop.show(self.home, self.app, [self.primary, self.aux])
        except Exception as exc:  # noqa: BLE001  工作线程的异常交给测试线程
            self.errors.append(exc)

    def open(self, app, token):
        assert app == self.app and token not in self.attempts
        self.attempts.append(token)
        if self.fail_open:
            self.fail_open = False
            raise OSError("合成打开失败")
        window = Process()
        (self.home / "run" / f"window-{token}").write_bytes(b"ready")
        self.windows.append(window)
        return window

    def activate(self, home, token):
        assert home == self.home and token == self.attempts[-1]
        assert self.windows[-1].poll() is None
        self.activated.append(token)
        return True

    def wait(self, predicate, *, timeout=6):
        deadline = monotonic() + timeout
        while not predicate():
            assert self.thread.is_alive(), self.errors
            assert monotonic() < deadline, "未等到窗口或后台状态变化"
            sleep(0.01)

    def start(self):
        self.thread.start()
        self.wait(lambda: self.windows and (self.home / "window.sock").is_socket())

    def reopen(self, mode="desktop"):
        with desktop.launch_slot(self.home, mode, timeout=8) as result:
            assert result is desktop.REATTACHED

    def finish(self):
        self.ended.set()
        self.windows[-1].terminate()
        self.thread.join(8)
        assert not self.thread.is_alive() and not self.errors, self.errors
        assert self.control.stopping and self.primary.poll() == 0
        assert not (self.home / "window.sock").exists()


@pytest.fixture
def launcher(monkeypatch):
    with TemporaryDirectory(prefix="as-") as folder:
        home = Path(folder)
        (home / "run").mkdir(mode=0o700)
        owner = Launcher(home)
        monkeypatch.setattr(desktop, "check_manager", lambda app: None)
        monkeypatch.setattr(desktop, "open_manager", owner.open)
        monkeypatch.setattr(desktop, "activate_manager", owner.activate)

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                req = json.loads(self.rfile.readline(4096))
                op = req["op"]
                assert op in ("updateStatus", "stopLocal")
                if op == "stopLocal" and owner.hold_reply:
                    owner.hold_reply = False
                    owner.delayed.set()
                    owner.release_reply.wait(15)
                    return
                try:
                    owner.control.window_request(req, self.connection)
                    result = {"ok": True, **owner.control.handle(req)}
                except Rejected as exc:
                    result = {"ok": False, "message": str(exc)}
                    if op == "stopLocal":
                        owner.blocked.set()
                if op == "updateStatus":
                    result.update(owner.status)
                self.wfile.write(json.dumps(result).encode() + b"\n")
                if op == "stopLocal" and result["ok"]:
                    owner.primary.terminate()

        with socketserver.ThreadingUnixStreamServer(str(home / "control.sock"), Handler) as server:
            (home / "control.sock").chmod(0o600)
            server.daemon_threads = True
            worker = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
            worker.start()
            try:
                yield owner
            finally:
                owner.release_reply.set()
                owner.primary.terminate()
                if owner.thread.ident:
                    owner.thread.join(5)
                server.shutdown()
                worker.join(2)


def test_simultaneous_finder_and_public_reopen_without_second_owner(launcher):
    o = launcher
    o.start()
    o.windows[0].terminate()
    o.wait(o.blocked.is_set)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(o.reopen, ("desktop", "public")))
    assert len(o.windows) == 2 and o.windows[-1].poll() is None
    with pytest.raises(local.Busy), local.exclusive(o.home, "service.lock"):
        pytest.fail("另一启动器不得接管守护")
    assert not o.control.stopping
    o.finish()


def test_initial_open_failure_and_auxiliary_exit_preserve_owner(launcher):
    o = launcher
    o.fail_open = True
    o.thread.start()
    o.wait(o.blocked.is_set)
    o.aux.terminate()
    o.reopen()
    assert len(o.attempts) == 2 and len(o.windows) == 1
    o.reopen()
    assert o.activated and len(o.windows) == 1
    o.finish()


def test_unanswered_stop_does_not_tear_down_guarded_session(launcher):
    o = launcher
    o.start()
    o.hold_reply = True
    o.windows[0].terminate()
    o.wait(o.delayed.is_set)
    # 第一条真实连接故意不返回任何字节直至客户端自身超时。
    o.wait(o.blocked.is_set, timeout=13)
    o.release_reply.set()
    o.reopen()
    assert len(o.windows) == 2 and o.primary.poll() is None
    o.finish()


def test_foreign_version_stopping_and_maintenance_cannot_open_manager(launcher):
    o = launcher
    o.start()
    for wrong in ({"version": "0.1.0"}, {"stopping": True}):
        o.status = wrong
        with pytest.raises(Rejected), desktop.launch_slot(o.home, "desktop", timeout=0):
            pytest.fail("不能跨版本或在退出期间重接")
    o.status = {}
    for mode in ("backup", "account"):
        with pytest.raises(local.Busy), desktop.launch_slot(o.home, mode, timeout=0):
            pytest.fail("维护和专户模式不能复用窗口")
    assert not o.activated and len(o.windows) == 1
    o.finish()


def test_account_server_without_finder_owner_is_not_reopenable(launcher):
    o = launcher
    o.control.account = object()
    o.control.window = None
    o.control.demo = None
    with (
        local.exclusive(o.home, "service.lock"),
        pytest.raises(Rejected),
        desktop.launch_slot(o.home, "desktop", timeout=0),
    ):
        pytest.fail("专户后台不能当作访达后台")
    assert not o.windows and not o.control.stopping


def test_reopening_from_local_does_not_rebuild_restart_or_open_twice(launcher, monkeypatch):
    o = launcher
    o.start()
    monkeypatch.setattr(local, "directory", lambda: o.home)
    monkeypatch.setattr(desktop, "next_release", lambda *_args, **_kwargs: None)

    def unexpected(*_args, **_kwargs):
        pytest.fail("重接不需要再启动数据库、构建界面或重复打开管理窗口")

    monkeypatch.setattr(local, "cluster", unexpected)
    monkeypatch.setattr(local, "services", unexpected)
    monkeypatch.setattr(desktop, "native_app", unexpected)
    monkeypatch.setattr(local, "subprocess", SimpleNamespace(run=unexpected))
    reader, writer = socket.socketpair()
    with reader, writer:
        reader.settimeout(2)
        local.run("desktop", channel=writer)
        assert reader.recv(1) == b"1"
    assert len(o.windows) == 1 and o.activated
    o.finish()


def test_wrong_folder_or_replaced_instance_never_activates(launcher):
    o = launcher
    o.start()
    o.status = {"root": "0" * 64}
    with pytest.raises(desktop.Incompatible), desktop.launch_slot(o.home, "desktop", timeout=0):
        pytest.fail("不能复用其它安装目录")
    o.status.clear()
    info = desktop.service_request(o.home, {"op": "updateStatus"})
    original = desktop._identity(o.home, info)
    foreign = desktop._identity(o.home / "run", info)
    assert not desktop.exchange(o.home / "window.sock", foreign)["ok"]
    # 第一次核对通过，在请求抵达窗口所有者之前，原控制进程已经被替换。
    o.control.instance = "b" * 32
    assert not desktop.exchange(o.home / "window.sock", original)["ok"]
    with pytest.raises(desktop.WindowUnavailable):
        o.reopen()
    assert not o.activated and len(o.windows) == 1
    o.control.instance = info["instance"]
    o.finish()


def test_stale_owner_cannot_stop_replacement_control(launcher):
    o = launcher
    o.start()
    o.control.instance = "b" * 32
    o.ended.set()
    o.windows[0].terminate()
    o.wait(o.blocked.is_set)
    assert not o.control.stopping and not o.primary.exited.is_set()
    o.primary.terminate()
    o.thread.join(3)
    assert not o.thread.is_alive() and not o.errors


def test_kernel_peer_and_current_token_are_both_required(launcher):
    o = launcher
    o.start()
    record = o.home / "run/current-window.json"
    o.wait(record.exists)
    token = o.attempts[0]
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(o.home / "peer.sock"))
        server.listen()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(str(o.home / "peer.sock"))
            with server.accept()[0] as peer:

                def check(token):
                    o.control.window_request({"op": "snapshot", "_window": token}, peer)

                check(token)
                o.windows[0].terminate()
                o.wait(o.blocked.is_set)
                o.reopen()
                with pytest.raises(Rejected):
                    check(token)
                current = o.attempts[-1]
                check(current)
                data = json.loads(record.read_bytes())
                record.write_text(json.dumps({**data, "pid": data["pid"] + 1}))
                with pytest.raises(Rejected):
                    check(current)
    o.finish()


@pytest.mark.parametrize("signal", [b"0", b"1"])
def test_guard_launch_returns_only_current_child_acknowledgement(monkeypatch, signal):
    def spawn(command, *, pass_fds, start_new_session, **_):
        assert command[-2] == "desktop-owner" and start_new_session
        assert pass_fds == (int(command[-1]),)
        with socket.socket(fileno=os.dup(pass_fds[0])) as child:
            child.sendall(signal)
        return SimpleNamespace(wait=lambda: 0)

    monkeypatch.setattr(desktop.subprocess, "Popen", spawn)
    if signal == b"1":
        desktop.guard_launcher()
    else:
        with pytest.raises(SystemExit) as failed:
            desktop.guard_launcher()
        assert failed.value.code == 17


def test_standalone_reopen_stays_resident_when_session_is_idle(launcher):
    o = launcher
    o.control.window = "standalone"
    o.control.reopenable = True
    o.ended.set()
    o.start()
    record = o.home / "run/current-window.json"
    o.wait(record.exists)
    o.windows[0].terminate()
    o.wait(lambda: not record.exists())
    o.reopen()
    assert len(o.windows) == 2 and not o.control.stopping
    desktop.service_request(o.home, {"op": "stopLocal", "confirmed": True})
    o.thread.join(4)
    assert not o.thread.is_alive() and not o.errors


def test_selected_newer_release_does_not_displace_compatible_owner(launcher, monkeypatch):
    o = launcher
    o.start()
    monkeypatch.setattr(local, "directory", lambda: o.home)
    monkeypatch.setattr(desktop, "next_release", lambda *_args, **_kwargs: o.home / "new-release")

    def unexpected(*args):
        pytest.fail("原后台仍在守护，不能切换运行目录或执行新版本")

    monkeypatch.setattr(local, "os", SimpleNamespace(chdir=unexpected, execv=unexpected))
    monkeypatch.setattr(local, "cluster", unexpected)
    local.run("public")
    assert len(o.windows) == 1 and o.activated
    o.finish()


def test_first_status_timeout_keeps_owner_until_same_instance_recovers(launcher, monkeypatch):
    o = launcher
    statuses = []
    send = desktop.service_request

    def first(home, req):
        if req["op"] == "updateStatus" and not statuses:
            statuses.append("timeout")
            raise TimeoutError
        return send(home, req)

    monkeypatch.setattr(desktop, "service_request", first)
    o.start()
    assert statuses == ["timeout"] and not o.control.stopping
    o.finish()
