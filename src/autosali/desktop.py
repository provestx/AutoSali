"""只由访达入口使用。启动用户已确认的版本，随界面退出而关闭本机服务。"""

import fcntl
import json
import os
import platform
import socket
import subprocess
import tempfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import uuid4

from autosali.local import VERSION, Busy, exclusive, managed, private, versions
from autosali.settings import Rejected
from autosali.updates.archive import package
from autosali.updates.incremental import checked_files
from autosali.updates.manager import Manager, atomic, inventory, write_files
from autosali.updates.payload import decode, read, require, sha, version
from autosali.updates.runtime import INSTALLED, run_step

# Intel 冷构建可能超过五分钟。仅延长本机构建，窗口回执和服务关闭时限保持不变。
BUILD_TIMEOUT = 600


def service_request(home, request):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(3)
        client.connect(str(home / "control.sock"))
        client.sendall(json.dumps(request).encode() + b"\n")
        with client.makefile("rb") as stream:
            reply = decode(stream.readline(4096))
        require(isinstance(reply, dict) and reply.get("ok") is True, "无法确认原后台状态")
        return reply


@contextmanager
def launch_slot(home, mode, *, timeout=25):
    """保留服务锁的唯一所有者。重开同版常驻窗口，短暂退出中只等待。"""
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
            if (
                info.get("version") == VERSION
                and info.get("reopenable") is True
                and info.get("stopping") is False
            ):
                yield True
                return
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
    """旧更新器把新版放在源码旁。仅为已有访达入口登记同一份已确认的正式发布。"""
    if managed(root) or not versions().is_dir() or not (home / "updates/state.json").is_file():
        return
    with exclusive(home, "update.lock"):
        agent = Manager(home, root)
        item = agent.state.get("installed")
        if not item or item.get("version") != VERSION or item.get("path") != str(root):
            return
        name = "AutoSali-" + VERSION
        require(root.name == name and root.resolve() == root)
        digest, files = checked_files(root)
        offer = agent.state.get("softwareOffer")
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
        agent.commit("software", "已将原应用图标关联至已确认安装的 " + VERSION, installed=entry)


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


def wait_for_window(home, window, procs, *, ready=None):
    """等待 open -W。退出时先让正在进行的更新或研究结束，绝不接管他人的服务。"""
    deadline = time.monotonic() + 60
    while all(proc.poll() is None for proc in procs):
        code = window.poll()
        if ready is not None:
            if ready.is_file() and ready.stat().st_size == 5 and read(ready, 5) == b"ready":
                print("启动阶段：管理窗口已显示", flush=True)
                ready = None
            elif code is not None or time.monotonic() >= deadline:
                raise Rejected("未收到本轮管理窗口的就绪信号，请核对启动记录后重新打开")
        if code is None:
            time.sleep(0.4)
            continue
        with (home / "update.lock").open("a") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                    client.settimeout(6)
                    client.connect(str(home / "control.sock"))
                    client.sendall(b'{"op":"stopLocal","confirmed":true}\n')
                    with client.makefile("rb") as reader:
                        reply = decode(reader.readline(4096))
            except (OSError, ValueError):
                if procs[0].poll() is not None:
                    break
                raise Rejected("无法确认本机后台停止") from None
            if reply.get("ok") is True:
                procs[0].wait(timeout=20)
                require(code == 0, "未能正常打开 AutoSali 窗口")
                break
        # 管理端在研究任务期间拒绝停止。继续等待，不取消任务。
        time.sleep(2)
    require(procs[0].poll() == 0, "后台进程意外退出，请重新打开 AutoSali")


def show(home, app, procs):
    token = str(uuid4())
    ready = home / "run" / ("window-" + token)
    window = subprocess.Popen(
        ["/usr/bin/open", "-n", "-W", app, "--args", "--autosali-window=" + token],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        wait_for_window(home, window, procs, ready=ready)
    finally:
        ready.unlink(missing_ok=True)
        if window.poll() is None:
            # 只结束等待用的 open 进程。主动停止后台后，窗口仍可用于回退。
            window.terminate()
            window.wait(timeout=5)
