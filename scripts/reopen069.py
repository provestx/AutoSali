"""只接回仍由原版 0.6.9 独占的管理窗口。外层已核验受管发行目录和解释器。"""

import fcntl
import hashlib
import json
import os
import platform
import plistlib
import re
import socket
import stat
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

RELEASE = "0.6.9"


class Refused(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Refused(reason)


def run(args, *, data=None, timeout=15):
    return (
        subprocess.run(args, input=data, capture_output=True, timeout=timeout, check=True)
        .stdout.decode("utf-8")
        .strip()
    )


def identity(path, predicate):
    info = path.lstat()
    require(
        predicate(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
        "管理通道、用户或权限不符",
    )
    return info.st_dev, info.st_ino


def check_process(root, home, pid, role):
    """用内核报告的对端 PID 串联控制子进程、启动进程和原服务锁。"""
    prefix = [str(root / ".venv/bin/python")]

    def process(current, tail):
        line = run(["/bin/ps", "-ww", "-p", str(current), "-o", "uid=,ppid=,command="])
        uid, parent, command = line.split(None, 2)
        expected = " ".join([*prefix, "-I", "-m", "autosali.local", *tail])
        require(int(uid) == os.getuid() and command == expected, "后台启动身份不符")
        files = run(["/usr/sbin/lsof", "-nP", "-a", "-p", str(current), "-d", "cwd", "-Fn"])
        require(files.splitlines().count("n" + str(root)) == 1, "后台运行目录不符")
        return int(parent)

    require(role in ("desktop", "public"), "非原版管理服务")
    parent = process(pid, ["child", "public" if role == "desktop" else "standalone"])
    process(parent, [role])
    lock = home / "service.lock"
    before = identity(lock, stat.S_ISREG)
    holders = run(["/usr/sbin/lsof", "-nP", "-t", "--", str(lock)]).splitlines()
    require(set(holders) == {str(parent)}, "无法确定原服务锁所属进程")
    fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        require(before == (info.st_dev, info.st_ino), "服务锁已变化")
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return parent
        raise Refused("原服务未持有独占锁")
    finally:
        os.close(fd)


def query(path, op, expected=None):
    require(op in ("snapshot", "updateStatus"), "禁止其他操作")
    inode = identity(path, stat.S_ISSOCK)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.settimeout(5)
        channel.connect(str(path))
        pid = channel.getsockopt(0, 2)  # Darwin SOL_LOCAL / LOCAL_PEERPID
        peer = (inode, pid)
        require(pid > 1 and expected in (None, peer), "控制进程已更换")
        channel.sendall(json.dumps({"op": op}).encode() + b"\n")
        with channel.makefile("rb") as stream:
            line = stream.readline(4194305)
        require(len(line) <= 4194304 and line.endswith(b"\n"), "控制回执不完整")
    result = json.loads(line)
    require(
        result.get("ok") is True and identity(path, stat.S_ISSOCK) == inode,
        "原后台拒绝核实或通道已更换",
    )
    return result, peer


def snapshot(data):
    demo = data.get("demo")
    require(
        data.get("mode") == "offline"
        and data.get("orderAccess") is False
        and data.get("accountRequested") is data.get("accountVerified") is False
        and data["account"] is None
        and isinstance(demo, dict)
        and isinstance(demo.get("state"), str)
        and bool(demo["state"])
        and demo.get("environment") == "demo"
        and demo.get("orderAccess") is False
        and all(type(demo.get(k)) is bool for k in ("pending", "hasPosition", "finishing"))
        and type(demo.get("reviewRequired", False)) is bool,
        "专户、模拟环境或风险状态未核实",
    )
    # 持仓、待核回执或收尾中的原后台尤其需要可见窗口，不把它们视作可停止许可。
    return any(demo.get(k) for k in ("pending", "hasPosition", "finishing", "reviewRequired"))


def manager(root):
    build = root / "macos/.build"
    stamp = build / "desktop.json"
    require(stamp.resolve() == stamp and stamp.stat().st_size <= 4096, "构建记录不安全")
    record = json.loads(stamp.read_bytes())
    require(
        record["version"] == RELEASE
        and record["arch"] == platform.machine()
        and re.fullmatch(r"pack\.[A-Za-z0-9]+", record["folder"]),
        "构建版本或架构不符",
    )
    app = build / record["folder"] / "AutoSali.app"
    require(app.resolve() == app and app.is_dir(), "原版管理应用目录异常")
    files = {}
    for path in sorted(app.rglob("*")):
        info = path.lstat()
        require(
            info.st_uid == os.getuid()
            and not info.st_mode & 0o022
            and (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)),
            "管理应用文件异常",
        )
        if stat.S_ISREG(info.st_mode):
            require(0 < info.st_size <= 128 * 1024 * 1024, "管理应用文件大小异常")
            files[str(path.relative_to(app))] = hashlib.sha256(path.read_bytes()).hexdigest()
    digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    require(digest == record["hash"], "原版管理应用摘要不符")
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    require(
        info["CFBundleIdentifier"] == "local.autosali.manager"
        and info["CFBundleVersion"] == "45"
        and info["CFBundleShortVersionString"] == RELEASE
        and info["CFBundleExecutable"] == "AutoSali"
        and os.access(app / "Contents/MacOS/AutoSali", os.X_OK),
        "原版管理应用身份不符",
    )
    run(["/usr/bin/codesign", "--verify", "--strict", str(app)], timeout=30)
    return app


APPKIT = """
import AppKit
import CoreGraphics
let app = URL(fileURLWithPath: CommandLine.arguments[1]).standardizedFileURL
let binary = app.appendingPathComponent("Contents/MacOS/AutoSali")
let home = CommandLine.arguments[2]
func managers() -> [NSRunningApplication] {
    NSRunningApplication.runningApplications(withBundleIdentifier: "local.autosali.manager")
}
func matches(_ process: NSRunningApplication) -> Bool {
    !process.isTerminated && process.bundleURL?.standardizedFileURL.path == app.path &&
    process.executableURL?.standardizedFileURL.path == binary.path
}
let existing = managers()
guard existing.count <= 1, existing.allSatisfy(matches) else { exit(11) }
var pid: pid_t = 0
if let original=existing.first {
    pid=original.processIdentifier
    _ = original.unhide()
    _ = original.activate(options:[.activateIgnoringOtherApps])
} else {
    let cfg = NSWorkspace.OpenConfiguration()
    cfg.activates = true
    cfg.createsNewApplicationInstance = false
    cfg.environment = ["AUTOSALI_HOME":home, "AUTOOKX_HOME":home, "AUTOSALI_ENV":"demo",
                       "HOME":(home as NSString).deletingLastPathComponent]
    NSWorkspace.shared.openApplication(at: app, configuration: cfg) { process,error in
        guard error == nil, let process=process, matches(process) else { exit(12) }
        pid=process.processIdentifier
    }
}
let deadline = Date().addingTimeInterval(20)
while Date() < deadline {
    RunLoop.current.run(until:Date().addingTimeInterval(0.1))
    let current = managers()
    guard current.count <= 1, current.allSatisfy(matches) else { exit(13) }
    if pid>1, let active=current.first, active.processIdentifier==pid,
       active.isFinishedLaunching, !active.isHidden,
       let windows=CGWindowListCopyWindowInfo([.optionOnScreenOnly,.excludeDesktopElements],kCGNullWindowID) as? [[String:Any]],
       windows.contains(where: { item in
           guard (item[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value == pid,
                 (item[kCGWindowLayer as String] as? NSNumber)?.intValue == 0,
                 let bounds=item[kCGWindowBounds as String] as? [String:Any]
           else { return false }
           return ((bounds["Width"] as? NSNumber)?.intValue ?? 0) >= 320 && ((bounds["Height"] as? NSNumber)?.intValue ?? 0) >= 240
       }) {
        print(pid)
        exit(0)
    }
}
exit(14)
"""


def show(app, home):
    output = run(
        ["/usr/bin/xcrun", "swift", "-", str(app), str(home)], data=APPKIT.encode(), timeout=75
    )
    require(output.isdecimal() and int(output) > 1, "未确认管理窗口")
    return int(output)


def needs_compat(demo):
    """只兼容旧版清理读故障时写出的空面板，绝不丢弃任一跨周期内容。"""
    if demo.get("horizonSeconds") != 900:
        return False
    for key in ("threePoints", "scanRows", "scanQueued", "scanWaiting"):
        require(demo.get(key) in (None, []), "检测到跨周期扫描数据，请保留后台并核对")
    require(
        demo.get("threeScan") is None
        and demo.get("nextThreeAt") is None
        and demo.get("publicFilters") in (None, {}),
        "检测到跨周期行情，请保留后台并核对",
    )
    return demo.get("threePoints") == []


def compatible_app(root, home):
    """原版 45 仅生成独立的管理端副本。固定旧清单和改动后两个文件的摘要。"""
    from autosali import desktop, local
    from autosali.updates.incremental import checked_files

    digest, files = checked_files(root)
    require(
        digest == "48ab0722235cba6aefa7ca04f2275e25a2b0c9adfc2f3487241c5dff1bd60494",
        "旧版清单不符",
    )
    changes = {
        "macos/Sources/AutoSaliCore/DemoSession.swift": (
            "featureSha256 == nil, canThree != true, threeScan == nil, threePoints == nil,",
            (
                "featureSha256 == nil, canThree != true, threeScan == nil, nextThreeAt == nil,\n"
                "        threePoints?.isEmpty != false, scanRows?.isEmpty != false,\n"
                "        scanQueued?.isEmpty != false, scanWaiting?.isEmpty != false, publicFilters?.isEmpty != false,"
            ),
            "56d9496c65dbff13a8dbfd3818a69041ff6430dd6bcb7834f1c6e29623d86eda",
        ),
        "macos/Sources/AutoSali/Console.swift": (
            'Text("AutoSali").font(',
            'Text("原版接回").font(',
            "4dc12d5ec753fb4adb187905ce40ff604945ef3c838774724da48b1683ded262",
        ),
    }
    for name, (old, new, expected) in changes.items():
        data = files[name].replace(old.encode(), new.encode())
        require(hashlib.sha256(data).hexdigest() == expected, "兼容界面来源不符")
        files[name] = data
    folder = home / "recovery-ui-069"
    if not os.path.lexists(folder):
        import tempfile

        with tempfile.TemporaryDirectory(dir=home, prefix=".recover-ui-") as tmp:
            stage = local.private(Path(tmp) / "source")
            for name, data in files.items():
                if name.startswith("macos/"):
                    target = stage / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with target.open("xb") as output:
                        output.write(data)
            desktop.native_app(stage / "macos", cache=True)
            manager(stage)
            require(not os.path.lexists(folder), "兼容窗口已存在")
            stage.rename(folder)
    identity(folder, stat.S_ISDIR)
    return manager(folder)


def reopen(root, home):
    require(
        root.name == "AutoSali-" + RELEASE and root.resolve() == root and home.resolve() == home,
        "原版程序或数据目录不符",
    )
    require(
        version("autosali") == RELEASE and Path(sys.prefix).resolve() == root / ".venv",
        "原版运行环境不符",
    )
    identity(home, stat.S_ISDIR)
    path = home / "control.sock"

    def check(old=None):
        info, peer = query(path, "updateStatus", old[0] if old else None)
        require(
            info.get("version") == RELEASE
            and info.get("stopping") is False
            and type(info.get("reopenable")) is bool
            and "window" not in info,
            "版本或运行状态不符",
        )
        role = "public" if info["reopenable"] else "desktop"
        owner = check_process(root, home, peer[1], role)
        current = (peer, owner, role)
        require(old in (None, current), "后台身份已更换")
        state, _ = query(path, "snapshot", peer)
        snapshot(state["data"])
        return current, needs_compat(state["data"]["demo"])

    first, compat = check()
    from autosali.local import exclusive

    with exclusive(home, "recovery-window.lock"):
        app = manager(root)
        if compat:
            app = compatible_app(root, home)
        require(check(first)[1] == compat, "会话状态已变化，请重试")
        try:
            pid = show(app, home)
        except subprocess.CalledProcessError as exc:
            if exc.returncode == 11:
                raise Refused(
                    "请仅退出已断开的旧管理窗口，再重试。切勿停止后台或强退进程。"
                ) from None
            raise
        check(first)
        return pid


def main():
    try:
        require(sys.platform == "darwin" and len(sys.argv) == 1, "仅限原版 Mac 管理窗口")
        roots = [
            Path.home() / name
            for name in (".autosali", ".autookx")
            if os.path.lexists(Path.home() / name)
        ]
        require(len(roots) == 1, "原版数据目录缺失或有歧义")
        pid = reopen(Path.cwd(), roots[0])
    except Refused as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception:  # noqa: BLE001  不输出控制回执、进程参数或用户路径
        print("未能核实原版后台或可见窗口，无权停止或重建服务", file=sys.stderr)
        return 1
    print("已接回原版窗口，PID", pid)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
