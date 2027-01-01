"""由原服务锁持有者串行管理窗口，活动会话不随界面退出。"""

import json
import os
import platform
import socket
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import uuid4

from autosali.local import VERSION, Busy, directory, exclusive, managed, private, versions
from autosali.settings import Rejected
from autosali.updates.archive import package
from autosali.updates.incremental import checked_files
from autosali.updates.manager import Manager, atomic, inventory, write_files
from autosali.updates.payload import decode, read, require, sha, version
from autosali.updates.runtime import INSTALLED, run_step

# Intel 冷构建可能超过五分钟。仅延长本机构建，窗口回执和服务关闭时限保持不变。
BUILD_TIMEOUT = 600


REATTACHED = object()


class Incompatible(Rejected):
    """版本、账户模式、所有者或目录不同，不尝试接管。"""


class WindowUnavailable(Rejected):
    """不能确认可见窗口，但不终止守护。"""


def _socket_info(path):
    info = path.lstat()
    require(
        stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
        "本机通道的所有者或权限异常",
    )
    return info


def exchange(path, request, timeout=3):
    _socket_info(path)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        client.connect(str(path))
        client.sendall(json.dumps(request).encode() + b"\n")
        with client.makefile("rb") as stream:
            reply = decode(stream.readline(4096))
        require(isinstance(reply, dict) and type(reply.get("ok")) is bool, "无法确认原后台状态")
        return reply


def service_request(home, request):
    reply = exchange(home / "control.sock", request)
    require(reply["ok"], "无法确认原后台状态")
    return reply


def _identity(home, info):
    stat_home = home.stat()
    return {
        "version": VERSION,
        "root": sha(os.fsencode(Path.cwd().resolve())),
        "home": [stat_home.st_dev, stat_home.st_ino],
        "instance": info["instance"],
        "window": info["window"],
    }


def _compatible(home, info):
    if info.get("window") not in ("desktop", "standalone") or not info.get("instance"):
        return False
    expected = _identity(home, info)
    return (
        info.get("stopping") is False
        and info.get("version") == VERSION
        and info.get("root") == expected["root"]
        and info.get("reopenable") is (info["window"] == "standalone")
    )


@contextmanager
def launch_slot(home, mode, *, timeout=25):
    """同一份程序只能请求原持锁进程显示窗口，绝不接管后台或等待活动会话退出。"""
    interactive = mode in ("desktop", "public")
    deadline = time.monotonic() + timeout
    waiting = False
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(exclusive(home, "service.lock"))
            except Busy:
                if not interactive:
                    raise
            else:
                yield False
                return
            try:
                info = service_request(home, {"op": "updateStatus"})
            except (OSError, ValueError):
                info = {}
            if info.get("stopping") is False:
                if _compatible(home, info):
                    print("启动阶段：正在接回原管理窗口", flush=True)
                    try:
                        response = exchange(home / "window.sock", _identity(home, info), 68)
                    except (FileNotFoundError, ConnectionRefusedError):
                        pass  # 仅在原进程启动、释放期间短暂等待
                    except (OSError, ValueError):
                        raise WindowUnavailable("原后台仍在运行，未确认窗口回执，请重试") from None
                    else:
                        if not response["ok"]:
                            raise WindowUnavailable("原后台暂不能显示窗口，请稍后重试")
                        yield REATTACHED
                        return
                elif (
                    info.get("version") == VERSION
                    and info.get("reopenable") is True
                    and "window" not in info
                ):
                    # 仅用于没有窗口管理器的同版常驻服务。
                    yield True
                    return
                else:
                    raise Incompatible(
                        "原后台的版本、启动目录或模式不同，请回到原入口核实并完成切换"
                    )
            if time.monotonic() >= deadline:
                raise Rejected("原后台仍在运行或维护中。请回到原窗口完成任务，或稍后重试。")
            if not waiting:
                print("启动阶段：等待原后台完成退出", flush=True)
                waiting = True
            time.sleep(0.4)


def verified_target(item):
    number = item["version"]
    version(number)
    folder = versions()
    dest = folder / ("AutoSali-" + number)
    require(
        str(dest) == item["path"] and dest.resolve() == dest and not dest.is_symlink(),
        "启动入口与安装记录不一致，请在原窗口的更新中心继续切换",
    )
    require(inventory(dest) == item["hash"], "新版文件校验失败，保留原版和备份")
    return dest


def next_release(home, root, *, source=False):
    """不扫描目录挑选最新版。只信任已确认、在应用私有目录中安装并通过复验的目标。"""
    if not source:
        require(managed(root), "请从已安装的 AutoSali 打开")
    item = Manager(home, root).state.get("installed")
    if source and (not item or item.get("managed") is not True):
        return None
    if not item or version(item["version"]) <= version(VERSION):
        return None
    return verified_target(item)


def align_launcher(home, root):
    """让直接下载的正式包与已存在的访达入口使用同一份受管副本。"""
    if managed(root) or not versions().is_dir() or not (home / "updates/state.json").is_file():
        return
    with exclusive(home, "update.lock"):
        agent = Manager(home, root)
        item = agent.state.get("installed")
        if not item:
            return
        name = "AutoSali-" + VERSION
        direct = version(item["version"]) < version(VERSION)
        if direct:
            if not (root / "SOURCE_COMMIT.txt").is_file():
                return
            from autosali.updates.delivery import fetch

            marker = home / "release"
            require(not marker.is_symlink(), "版本记录异常，未切换")
            if marker.exists():
                require(version(marker.read_text().strip()) <= version(VERSION), "禁止旧程序自动降级")
            print("启动阶段：核对直接下载包与签名发行目录", flush=True)
            offer = fetch("software")
            require(offer["version"] == VERSION, "请下载当前正式版完整包再打开，原图标未变")
        elif item.get("version") == VERSION and item.get("managed") is True:
            return verified_target(item)
        elif item.get("version") == VERSION and item.get("path") == str(root):
            offer = agent.state.get("softwareOffer")
        else:
            return
        require(root.resolve() == root and (direct or root.name == name))
        digest, files = checked_files(root)
        if direct:
            item = {"version": VERSION, "hash": digest}
        require(digest == item["hash"] and isinstance(offer, dict) and offer["version"] == VERSION)
        require(files["SOURCE_COMMIT.txt"] == (offer["commit"] + "\n").encode())
        raw = package(name, files)
        require(sha(raw) == offer["digest"] and len(raw) == offer["bytes"])
        parent = versions()
        require(parent.resolve() == parent)
        private(parent.parent)
        private(parent)
        dest = parent / name
        if not os.path.lexists(dest):
            with tempfile.TemporaryDirectory(dir=parent, prefix=".AutoSali-") as stage:
                folder = private(Path(stage) / "data")
                write_files(folder, {**files, "SHA256SUMS": read(root / "SHA256SUMS")})
                require(inventory(folder) == digest and not os.path.lexists(dest))
                folder.rename(dest)
        entry = dict(item, path=str(dest), managed=True)
        verified_target(entry)
        if direct:
            from autosali.updates.runtime import prepare_release

            prepare_release(dest, VERSION, lambda text: print(text, flush=True), digest)
            verified_target(entry)
        agent.commit(
            "software",
            "已将原应用图标关联至已确认安装的 " + VERSION,
            installed=entry,
            softwareOffer=offer,
            softwareSummary=None,
        )
        return dest


def app_hash(app):
    files = {}
    require(app.is_dir() and not app.is_symlink())
    for path in sorted(app.rglob("*")):
        require(not path.is_symlink())
        if path.is_file():
            files[str(path.relative_to(app))] = sha(read(path, 128 * 1024 * 1024))
    require("Contents/MacOS/AutoSali" in files and "Contents/Info.plist" in files)
    return sha(json.dumps(files, sort_keys=True).encode())


def native_app(mac, *, cache, release=VERSION):
    stamp = mac / ".build" / "desktop.json"
    arch = platform.machine()
    if cache and stamp.is_file():
        try:
            record = decode(read(stamp, 4096))
            app = stamp.parent / record["folder"] / "AutoSali.app"
            if (
                app.parent.parent == stamp.parent
                and app.parent.name.startswith("pack.")
                and not app.parent.is_symlink()
                and record["version"] == release
                and record["arch"] == arch
                and record["hash"] == app_hash(app)
                and subprocess.run(
                    ["/usr/bin/codesign", "--verify", "--strict", app],
                    capture_output=True,
                    check=False,
                    timeout=30,
                ).returncode
                == 0
            ):
                return app
        except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
            pass
    print(f"启动阶段：构建和签名 Mac 界面（最多 {BUILD_TIMEOUT} 秒）", flush=True)
    prior = set(mac.glob(".build/pack.*/AutoSali.app"))
    run_step(
        ["/bin/bash", INSTALLED / "macos/Scripts/build-mac.sh", "--prepare"],
        mac,
        BUILD_TIMEOUT,
        "原生应用构建或签名失败，请检查开发工具和可用空间",
    )
    apps = set(mac.glob(".build/pack.*/AutoSali.app")) - prior
    require(len(apps) == 1, "无法确定本轮应用位置")
    app = apps.pop()
    run_step(["/usr/bin/codesign", "--verify", "--strict", app], mac, 30, "原生应用签名校验失败")
    if cache:
        record = {
            "folder": app.parent.name,
            "version": release,
            "arch": arch,
            "hash": app_hash(app),
        }
        atomic(stamp, json.dumps(record).encode())
    return app


def check_manager(app):
    """重开前再次验证启动时选中的程序，不重建、不采纳新路径。"""
    mac = Path.cwd() / "macos"
    require(app.parent.parent == mac / ".build" and not app.parent.is_symlink())
    stamp = decode(read(mac / ".build/desktop.json", 4096))
    require(
        stamp.get("folder") == app.parent.name
        and stamp.get("arch") == platform.machine()
        and stamp.get("version") == VERSION
        and stamp.get("hash") == app_hash(app)
    )
    run_step(["/usr/bin/codesign", "--verify", "--strict", app], mac, 15, "原生应用签名校验失败")


def open_manager(app, token):
    # 直接持有已验签的管理进程 PID。open -W 的 PID 属于等待工具，不属于管理窗口。
    return subprocess.Popen(
        [app / "Contents/MacOS/AutoSali", "--autosali-window=" + token],
        env={**os.environ, "AUTOSALI_HOME": str(directory())},
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def activate_manager(home, token):
    focus = home / "run" / ("focus-" + token)
    atomic(focus, b"focus")
    try:
        for _ in range(50):
            if not focus.exists():
                return True
            time.sleep(0.1)
        return False
    finally:
        focus.unlink(missing_ok=True)


def _ready(path):
    try:
        return path.is_file() and read(path, 5) == b"ready"
    except (OSError, ValueError):
        return False  # 原生客户端可能刚创建回执但尚未写完


def _stop_idle(home, instance=None):
    # 非阻塞：更新器可能已持锁等待后台退出。会话、持仓和研究条件由原控制进程原子核实。
    try:
        with exclusive(home, "update.lock"):
            request = {"op": "stopLocal", "confirmed": True}
            if instance:
                request["instance"] = instance
            return exchange(home / "control.sock", request)["ok"]
    except (OSError, ValueError):
        return False


def wait_for_window(home, window, procs, *, ready=None):
    """无重开通道的兼容路径，停止请求失败也不能撕掉服务。"""
    deadline = time.monotonic() + 60
    while procs[0].poll() is None:
        code = window.poll()
        if ready is not None:
            if _ready(ready):
                ready = None
            elif code is not None or time.monotonic() >= deadline:
                raise Rejected("未收到本轮管理窗口的就绪信号，请核对启动记录后重新打开")
        if code is not None and _stop_idle(home):
            break
        time.sleep(0.4)
    status = procs[0].poll()
    if status is None:
        status = procs[0].wait(timeout=20)
    require(status == 0, "后台进程意外退出，请重新打开 AutoSali")


@contextmanager
def window_listener(home):
    """只由 service.lock 持有者创建。拒绝覆盖文件、链接、活跃端点或他人套接字。"""
    path = home / "window.sock"
    if os.path.lexists(path):
        previous = _socket_info(path)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(1)
            try:
                probe.connect(str(path))
            except ConnectionRefusedError:
                require(os.path.samestat(previous, path.lstat()))
                path.unlink()
            else:
                raise Rejected("原窗口管理器尚未退出")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(path))
        path.chmod(0o600)
        info = _socket_info(path)
        try:
            server.listen(16)
            server.settimeout(0.2)
            yield server
        finally:
            if path.exists() and os.path.samestat(info, path.lstat()):
                path.unlink()


def guard_launcher():
    """从访达分离服务锁持有者。旧图标也能在就绪后立即结束本次启动任务。"""
    reader, writer = socket.socketpair()
    with reader, writer:
        child = subprocess.Popen(
            [sys.executable, "-I", "-m", "autosali.local", "desktop-owner", str(writer.fileno())],
            pass_fds=(writer.fileno(),),
            start_new_session=True,
            stdin=subprocess.DEVNULL,
        )
        writer.close()
        status = reader.recv(1)
        if status == b"1":
            # 保留旧版更新器读取本轮就绪信号的时间。
            time.sleep(1)
            return
        if status == b"0":
            raise SystemExit(17)
        raise SystemExit(child.wait() or 17)


def announce(channel, ok):
    if ok:
        print("启动阶段：管理窗口已显示", flush=True)
    else:
        print("启动阶段：窗口未确认，已保留后台安全检查", flush=True)
    if channel is not None and channel.fileno() >= 0:
        try:
            channel.sendall(b"1" if ok else b"0")
        except OSError:
            pass  # 外壳退出不影响正在工作的后台
        channel.close()


class WindowOwner:
    def __init__(self, home, app, info):
        self.home, self.app = home, app
        self.identity = _identity(home, info)
        self.record = private(home / "run") / "current-window.json"
        self.window = self.token = None
        self.confirmed = False

    def alive(self):
        return self.window is not None and self.window.poll() is None

    def clear(self):
        if self.token:
            try:
                if self.record.exists():
                    current = decode(read(self.record, 1024))
                    if (
                        current.get("instance") == self.identity["instance"]
                        and current.get("token") == self.token
                    ):
                        self.record.unlink(missing_ok=True)
                (self.home / "run" / ("window-" + self.token)).unlink(missing_ok=True)
            except (OSError, ValueError, AttributeError):
                pass
        self.window = self.token = None
        self.confirmed = False

    def display(self):
        try:
            if self.alive():
                if self.confirmed or _ready(self.home / "run" / ("window-" + self.token)):
                    self.confirmed = True
                    if activate_manager(self.home, self.token) and self.alive():
                        return True
                if self.alive():
                    return False
            self.clear()
            check_manager(self.app)
            self.token = str(uuid4())
            self.window = open_manager(self.app, self.token)
            atomic(
                self.record,
                json.dumps(
                    {
                        "instance": self.identity["instance"],
                        "pid": self.window.pid,
                        "token": self.token,
                    }
                ).encode(),
            )
            deadline = time.monotonic() + 60
            ready = self.home / "run" / ("window-" + self.token)
            while self.alive() and time.monotonic() < deadline:
                if _ready(ready):
                    self.confirmed = True
                    return True
                time.sleep(0.1)
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            pass
        return False

    def handle(self, client):
        ok = False
        try:
            client.settimeout(1)
            with client.makefile("rb") as reader:
                request = decode(reader.readline(1024))
            if request == self.identity:
                info = service_request(self.home, {"op": "updateStatus"})
                if _compatible(self.home, info) and _identity(self.home, info) == self.identity:
                    ok = self.display()
        except (OSError, ValueError, RecursionError):
            pass
        try:
            client.sendall(json.dumps({"ok": ok}).encode() + b"\n")
        except OSError:
            pass


def show(home, app, procs, *, channel=None):
    """主动关窗和崩溃都只丢弃该窗口。主进程自行结束前始终保留锁、服务和数据库。"""
    deadline = time.monotonic() + 15
    while procs[0].poll() is None:
        try:
            info = service_request(home, {"op": "updateStatus"})
        except (OSError, ValueError):
            if channel is not None and channel.fileno() >= 0 and time.monotonic() >= deadline:
                announce(channel, False)
            time.sleep(0.4)
            continue
        require(_compatible(home, info), "窗口与本机后台不匹配")
        break
    else:
        raise Rejected("后台在打开窗口前已退出")
    owner = WindowOwner(home, app, info)
    with window_listener(home) as listener:
        try:
            # 已告知外壳启动超时后，等待用户下一次主动重开，不延迟弹窗。
            if channel is None or channel.fileno() >= 0:
                announce(channel, owner.display())
            retry = 0
            while procs[0].poll() is None:
                try:
                    client, _ = listener.accept()
                except TimeoutError:
                    pass
                else:
                    with client:
                        owner.handle(client)
                if owner.alive():
                    retry = 0
                    continue
                if owner.token:
                    owner.clear()
                if info["window"] == "desktop" and time.monotonic() >= retry:
                    _stop_idle(home, info["instance"])
                    retry = time.monotonic() + 2
        finally:
            owner.clear()
    require(procs[0].poll() == 0, "后台进程意外退出，请重新打开 AutoSali")
