"""面向单台 Mac 的本机套件。进程分离，数据库仅监听用户私有目录的 Unix 套接字。"""

import asyncio
import fcntl
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from importlib.metadata import distribution, version
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo

from .control.server import directory, serve
from .okx.wire import Rejected, check_environment
from .store import database

VERSION = version("autookx")
PORT = "55434"
DB = "autookx_local"


def private(path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Rejected("本机数据目录须为本人所有，权限为 0700")
    return path


@contextmanager
def exclusive(home, name):
    with (home / name).open("a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Rejected("已有本机服务或维护任务，请回到原终端停止后再启动") from None
        yield


def pg(name, *args, check=True):
    binaries = distribution("pgserver").locate_file("pgserver/pginstall/bin")

    return subprocess.run(
        [binaries / name, *args],
        check=check,
        stdin=subprocess.DEVNULL,
        capture_output=True,
    )


def backup(home, dsn):
    folder = private(home / "backups")
    dest = folder / (time.strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8] + ".dump")
    pending = dest.with_suffix(".pending")
    pg("pg_dump", "--no-owner", "--no-acl", "--format=custom", "--file", pending, "--dbname", dsn)
    listing = pg("pg_restore", "--list", pending).stdout
    if b"TABLE DATA autookx offline_accounts" not in listing:
        raise Rejected("备份缺少离线账本，停止更新")
    pending.replace(dest)
    print("本机数据库已备份到", dest, flush=True)
    return dest


@contextmanager
def cluster(home):
    data = home / "pg16"
    run = private(home / "run")
    if len(os.fsencode(run)) > 84 or any(x in str(run) for x in (",", "'", "\n", "\\", '"')):
        raise Rejected("用户目录包含不兼容字符或本机套接字路径过长")
    if data.is_symlink():
        raise Rejected("拒绝使用链接的数据库目录")
    if not data.exists():
        print("正在初始化独立 PostgreSQL 数据库…", flush=True)
        pg(
            "initdb",
            "-D",
            data,
            "--auth-local=peer",
            "--auth-host=reject",
            "-E",
            "UTF8",
            "--locale=C",
            "-c",
            "listen_addresses=",
            "-c",
            f"unix_socket_directories={run}",
            "-c",
            f"port={PORT}",
        )
    private(data)
    if (data / "PG_VERSION").read_text().strip() != "16":
        raise Rejected("数据库主版本不匹配。请保留原目录，暂停升级")
    started = pg("pg_ctl", "-D", data, "status", check=False).returncode != 0
    if started:
        pg("pg_ctl", "-D", data, "-l", home / "postgres.log", "-w", "start")
    admin = make_conninfo(host=str(run), port=PORT, dbname="postgres", connect_timeout="5")
    dsn = make_conninfo(admin, dbname=DB)
    owned = started
    try:
        with psycopg.connect(admin, autocommit=True) as conn:
            if conn.execute("SHOW listen_addresses").fetchone()[0] or not Path(
                conn.execute("SHOW data_directory").fetchone()[0]
            ).samefile(data):
                raise Rejected("数据库监听或路径不匹配，拒绝接管")
            owned = True
            if not conn.execute("SELECT 1 FROM pg_database WHERE datname=%s", (DB,)).fetchone():
                conn.execute("CREATE DATABASE autookx_local")
        marker = home / "release"
        old = marker.read_text().strip() if marker.is_file() else None
        if old != VERSION:
            if old and tuple(map(int, old.split("."))) > tuple(map(int, VERSION.split("."))):
                raise Rejected("数据库已由更新版本使用，禁止旧程序自动降级")
            with psycopg.connect(dsn) as conn:
                if conn.execute("SELECT to_regclass('autookx.offline_accounts')").fetchone()[0]:
                    backup(home, dsn)
        with database(dsn):
            pass
        if old != VERSION:
            tmp = home / "release.pending"
            tmp.write_text(VERSION + "\n")
            tmp.replace(marker)
        yield dsn
    finally:
        if owned:
            pg("pg_ctl", "-D", data, "-w", "stop", "-m", "fast")


def child(role):
    dsn = os.environ["AUTOOKX_DSN"]
    home = directory()
    if role in ("public", "account"):
        keys = None
        if role == "account":
            from .vault import keychain, load

            keys = load(keychain())
        asyncio.run(serve(dsn, home / "history", home / "reports", keys=keys))
    elif role == "observer":
        from .observer import observe

        asyncio.run(observe(dsn))
    elif role == "guard":
        from .guard import guard

        guard(dsn, market=True, show=lambda status: None)
    else:
        raise Rejected("未知本机进程")


def connected(home):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(3)
        try:
            client.connect(str(home / "control.sock"))
            client.sendall(b'{"op":"snapshot"}\n')
            with client.makefile("rb") as f:
                reply = json.loads(f.readline(4194305))
        except (OSError, ValueError):
            return False
        state = reply.get("data", {})
        return (
            reply.get("ok") is True
            and state.get("orderAccess") is False
            and state.get("mode") == "offline"
        )


@contextmanager
def services(home, dsn, mode, *, market=True):
    if mode not in ("public", "account"):
        raise Rejected("不支持此启动模式")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AUTOOKX_", "PG"))}
    env.update(AUTOOKX_DSN=dsn, AUTOOKX_HOME=str(home), AUTOOKX_ENV="demo")
    procs = []

    def launch(role):
        procs.append(
            subprocess.Popen(
                [sys.executable, "-I", "-m", "autookx.local", "child", role],
                env=env,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
        )

    try:
        launch(mode)
        for _ in range(600):
            if procs[0].poll() is not None:
                raise Rejected("管理进程未就绪，如使用专户请先完成配置")
            if connected(home) and procs[0].poll() is None:
                break
            time.sleep(0.1)
        else:
            raise Rejected("管理服务启动超时")
        if market:
            launch("observer")
            launch("guard")
        yield procs
    finally:
        for proc in reversed(procs):
            if proc.poll() is None:
                proc.send_signal(signal.SIGINT)
        for proc in procs:
            try:
                proc.wait(timeout=12)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def history(home):
    from .research.files import download
    from .research.prepare import prepare

    root = home / "history"
    if (root / "parquet" / "summary.json").exists():
        print("已安装本期研究数据，保留现有输入。")
        return
    print("准备 70 天原始日包和研究缓存，需要网络和约 5 GB 可用空间。", flush=True)
    manifest = download(root, 1791993600000, 1798041600000)
    if manifest["missing"]:
        raise Rejected("部分日包尚未下载，请重新运行 history.command")
    totals = prepare(root)
    print("数据已就绪，分钟线条数", totals["分钟线"])


def run(mode):
    home = directory()
    if mode == "history":
        with exclusive(home, "history.lock"):
            history(home)
        return
    if mode == "api":
        from . import vault

        raise SystemExit(vault.main())
    if mode not in ("public", "account", "backup"):
        raise Rejected("不支持此本机命令")
    with exclusive(home, "service.lock"):
        if connected(home):
            raise Rejected("本机管理服务正在运行，请先关闭原服务")
        app = None
        if mode != "backup":
            root = Path.cwd() / "macos"
            print("正在构建并校验 AutoOKX 原生应用…", flush=True)
            prior = set(root.glob(".build/pack.*/AutoOKX.app"))
            subprocess.run(["/bin/bash", "Scripts/build-mac.sh"], cwd=root, check=True)
            apps = set(root.glob(".build/pack.*/AutoOKX.app")) - prior
            if len(apps) != 1:
                raise Rejected("无法确定本轮应用位置")
            app = apps.pop()
        with cluster(home) as dsn:
            if mode == "backup":
                backup(home, dsn)
                return
            with services(home, dsn, mode) as procs:
                subprocess.run(["/usr/bin/open", "-n", app], check=True)
                print("后台运行中。行情首次补齐需要几分钟。关闭应用不会停止后台。", flush=True)
                print("停止请在本终端按 Ctrl+C。实盘和模拟盘发单均未启用。", flush=True)
                while all(p.poll() is None for p in procs):
                    time.sleep(1)
                raise Rejected("后台进程意外退出，服务已停止，请核对终端提示")


def main():
    os.umask(0o077)
    check_environment()
    if len(sys.argv) == 3 and sys.argv[1] == "child":
        child(sys.argv[2])
    elif len(sys.argv) == 2:
        run(sys.argv[1])
    else:
        raise Rejected("请从版本包中的命令文件启动")


if __name__ == "__main__":

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    try:
        main()
    except KeyboardInterrupt:
        print("进程已停止。")
    except Rejected as exc:
        print("操作中止 ·", exc, file=sys.stderr)
        raise SystemExit(1) from None
    except Exception as exc:  # noqa: BLE001  本地启动器不把数据库、凭证和私有路径写入诊断
        print(
            f"本机服务启动或运行失败（{type(exc).__name__}）。请核实开发工具、磁盘空间和数据目录权限。",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
