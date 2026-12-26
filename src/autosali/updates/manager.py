"""本机双通道更新。软件并排安装，模型只切换离线浏览副本，两者均不启动下载的代码。"""

import json
import os
import re
import socket
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo

from autosali.local import (
    DB,
    OLD_DB,
    PORT,
    VERSION,
    backup,
    cluster,
    connected,
    exclusive,
    local_name,
    private,
    write_marker,
)
from autosali.settings import Rejected
from autosali.store import select_path

from .archive import SOFTWARE_PATHS
from .delivery import fetch
from .payload import (
    LEGACY_PIN,
    PIN,
    decode,
    manifest,
    model,
    read,
    require,
    safe_name,
    sha,
    software,
    sql_hashes,
    version,
)


def atomic(path, data):
    tmp = path.parent / (uuid4().hex + ".pending")
    with tmp.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(path)


def write_files(folder, files):
    for name, data in files.items():
        safe_name(name)
        dest = folder / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as f:
            f.write(data)
        dest.chmod(0o700 if name.endswith((".command", ".sh")) else 0o600)


def inventory(root):
    """安装包用文件清单，旧版更新器克隆的目录用受版本控制文件生成同一清单。"""
    require(root.is_dir() and not root.is_symlink(), "找不到先前的完整版本目录")
    sums = root / "SHA256SUMS"
    files = {}
    if sums.is_file():
        listing = read(sums, 512 * 1024)
        for row in listing.decode().splitlines():
            digest, path = row.split("  ", 1)
            safe_name(path)
            file = root / path
            require(file.resolve().is_relative_to(root.resolve()) and not file.is_symlink())
            require(
                path not in files and sha(read(file)) == digest, "已安装文件发生变化，禁止自动回退"
            )
            files[path] = digest
        require(set(files) >= {"pyproject.toml", "start.command", "uv.lock", "SOURCE_COMMIT.txt"})
        return sha(listing)
    require((root / ".git").is_dir(), "当前目录缺少可信的版本清单")

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", root, "-c", "core.hooksPath=/dev/null", *args],
            stderr=subprocess.DEVNULL,
            timeout=15,
        )

    for path in git("ls-files", "-z", *SOFTWARE_PATHS).decode().split("\0")[:-1]:
        safe_name(path)
        require((root / path).resolve().is_relative_to(root.resolve()))
        files[path] = read(root / path)
    files["SOURCE_COMMIT.txt"] = git("rev-parse", "HEAD")
    return sha(manifest(files))


@contextmanager
def local_database(home, *, stopped=False):
    if connected(home):
        require(not stopped, "请先点“停止后台”，等待停止完成后再回退")
        admin = make_conninfo(
            host=str(home / "run"), port=PORT, dbname="postgres", connect_timeout="4"
        )
        with psycopg.connect(admin) as conn:
            name = local_name(conn)
            require(
                name in (DB, OLD_DB)
                and not conn.execute("SHOW listen_addresses").fetchone()[0]
                and Path(conn.execute("SHOW data_directory").fetchone()[0]).samefile(home / "pg16"),
                "本机数据库身份不符",
            )
        yield make_conninfo(admin, dbname=name)
    else:
        with exclusive(home, "service.lock"), cluster(home, maintenance=True) as dsn:
            yield dsn


def snapshot(home):
    with local_database(home) as dsn:
        return backup(home, dsn)


def prior_install(root, home):
    if not (home / "release").exists() or not (home / "legacy-storage").exists():
        return None
    path = root.parent / "AutoOKX-0.3.0"
    if not path.is_dir():
        return None
    try:
        if inventory(path) == LEGACY_PIN:
            return {"version": "0.3.0", "path": str(path), "hash": LEGACY_PIN}
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


class Manager:
    def __init__(self, home, root, progress=lambda _: None):
        self.home = home
        self.root = root.resolve()
        self.progress = progress
        self.space = private(home / "updates")
        self.index = self.space / "state.json"
        self.state = decode(read(self.index, 131072)) if self.index.exists() else {}
        if "previousSoftware" not in self.state:
            self.state["previousSoftware"] = prior_install(self.root, self.home)

    def commit(self, channel, text, **values):
        events = [
            {"at": time.time_ns() // 1_000_000, "channel": channel, "text": text},
            *self.state.get("events", []),
        ][:40]
        state = {**self.state, **values, "events": events}
        atomic(self.index, json.dumps(state, ensure_ascii=False).encode())
        self.state = state

    def report(self):
        data = {
            "events": self.state.get("events", []),
            "running": connected(self.home),
            "legacy": (self.home / "legacy-storage").is_file(),
            "software": VERSION,
        }
        for field in ("previousSoftware", "installed"):
            if target := self.state.get(field):
                data[field] = target["version"]
                if field == "installed":
                    data["installedPath"] = target["path"]
        for field in ("model", "previousModel"):
            if token := self.state.get(field):
                try:
                    card, folder = self.load_model(token)
                    data[field] = card
                    if field == "model":
                        data["modelPath"] = str(folder / "model.json")
                except Exception:  # noqa: BLE001  展示损坏状态，仍允许回退
                    data["damaged"] = True
        data["canRevertModel"] = bool(self.state.get("model") or self.state.get("previousModel"))
        return data

    def load_model(self, token):
        require(re.fullmatch("[0-9a-f]{64}", token))
        folder = private(self.space / "models") / token
        require(folder.is_dir() and not folder.is_symlink())
        card, files = model(read(folder / "package.zip"), token)
        for name, buf in files.items():
            require(read(folder / name) == buf, "模型副本发生变化，请重新核对")
        return card, folder

    def import_model(self, raw, pin):
        card, files = model(raw, pin)
        require(pin != self.state.get("model"), "当前已是这份模型")
        root = private(self.space / "models")
        target = root / pin
        if os.path.lexists(target):
            self.load_model(pin)
        else:
            with tempfile.TemporaryDirectory(dir=root) as stage:
                fresh = private(Path(stage) / "model")
                write_files(fresh, {**files, "package.zip": raw})
                fresh.rename(target)
        name = card["manifest"]["version"]
        self.commit(
            "model",
            f"已校验并导入 ProvMO {name}，仅供离线查看",
            model=pin,
            previousModel=self.state.get("model"),
        )
        return f"ProvMO {name} 已导入。未启用交易或策略。"

    def revert_model(self):
        previous = self.state.get("previousModel")
        current = self.state.get("model")
        require(previous or current, "没有可回退的模型")
        if previous:
            self.load_model(previous)
        self.commit("model", "已回退离线浏览版本", model=previous, previousModel=current)
        return "已回退至上一模型" if previous else "已撤销导入，恢复内置研究摘要"

    def install(self, raw, pin):
        release, files = software(raw, pin, VERSION)
        installed = self.state.get("installed")
        require(
            not installed or version(installed["version"]) <= version(VERSION),
            "请先打开已安装的新版或回退",
        )
        dest = self.root.parent / ("AutoSali-" + release)
        require(not os.path.lexists(dest), "目标目录已存在，未覆盖")
        previous = {"version": VERSION, "path": str(self.root), "hash": inventory(self.root)}
        self.progress("正在备份并核对本机数据库")
        saved = snapshot(self.home)
        self.progress("正在写入独立目录并逐文件复验")
        with tempfile.TemporaryDirectory(dir=self.root.parent, prefix=".AutoSali-") as stage:
            source = private(Path(stage) / "data")
            write_files(source, files)
            checksum = inventory(source)
            require(checksum == sha(files["SHA256SUMS"]))
            require(not os.path.lexists(dest), "目标目录已存在，未覆盖")
            source.rename(dest)
            try:
                self.commit(
                    "software",
                    f"已并排安装 {release} · 备份 {saved.name}",
                    previousSoftware=previous,
                    installed={"version": release, "path": str(dest), "hash": checksum},
                )
            except BaseException:
                dest.rename(source)
                raise
        return f"已安装 {release}。停止后台后从新目录打开 start.command。原版本仍保留。"

    def revert_app(self):
        target = self.state.get("previousSoftware")
        require(target, "没有已验证的上一版本")
        path = Path(target["path"])
        require(inventory(path) == target["hash"], "上一版本文件变化，已停止回退")
        target_version = target["version"]
        old = target_version == "0.3.0"
        if old:
            require(target["hash"] == LEGACY_PIN)
        sql = path / "src" / ("autookx" if old else "autosali") / "sql"
        require(
            {p.name: sha(read(p)) for p in sql.glob("*.sql")} == sql_hashes(),
            "数据库结构不同，不能安全回退",
        )
        self.progress("核对迁移记录和上一版文件，保存回退前备份")
        with local_database(self.home, stopped=True) as dsn:
            with psycopg.connect(dsn) as db:
                select_path(db)
                require(not old or db.info.dbname == OLD_DB, "全新安装不能切换到旧数据库")
                require(
                    dict(db.execute("SELECT name,digest FROM revisions")) == sql_hashes(),
                    "迁移记录不兼容",
                )
            saved = backup(self.home, dsn)
            marker = (self.home / "release").read_text().strip()
            require(version(marker) >= version(target_version))
            require(
                marker in (VERSION, target_version, self.state.get("installed", {}).get("version")),
                "当前版本与回退记录不符",
            )
            write_marker(self.home, target_version)
            try:
                self.commit(
                    "software",
                    f"回退至 {target_version} · 备份 {saved.name}",
                    installed=target,
                    previousSoftware=None,
                )
            except BaseException:
                write_marker(self.home, marker)
                raise
        return "已核对上一版并恢复兼容标记。请从保留目录打开 start.command。"

    def execute(self, request):
        op = request["op"]
        channel = request["channel"]
        require(channel in ("model", "software"))
        if op == "status":
            return "已核对本机版本", None
        if op == "check":
            self.progress("正在核对私有仓库版本")
            info = fetch(channel)
            message = "已读取 GitHub 版本 " + info["version"]
            self.commit(channel, message)
            return message, info
        require(request.get("confirmed") is True, "请先确认本机操作")
        if op == "locate" and channel == "software":
            path = Path(request["file"]).resolve()
            require(
                (self.home / "legacy-storage").is_file() and inventory(path) == LEGACY_PIN,
                "需要原始 0.3.0 目录和已核对的旧库",
            )
            prior = {"version": "0.3.0", "hash": LEGACY_PIN, "path": str(path)}
            self.commit(channel, "已核对原始 0.3.0 目录", previousSoftware=prior)
            return "已识别原始 0.3.0，可停止后台后回退", None
        if op == "stop" and channel == "software":
            self.progress("正在停止管理、行情、守护与数据库")
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(6)
                client.connect(str(self.home / "control.sock"))
                client.sendall(b'{"op":"stopLocal","confirmed":true}\n')
                with client.makefile("rb") as reader:
                    answer = decode(reader.readline(4096))
                require(answer.get("ok") is True, "暂不能停止，请核对研究任务和本机后台")
            for _ in range(180):
                if (
                    not (self.home / "pg16/postmaster.pid").exists()
                    and not (self.home / "control.sock").exists()
                ):
                    self.commit(channel, "本机后台已停止")
                    return "本机后台已停止，可打开其他版本", None
                time.sleep(0.25)
            raise Rejected("未确认后台完全停止，请稍后重新检查")
        if op == "backup" and channel == "software":
            self.progress("正在导出数据库并检查备份目录")
            saved = snapshot(self.home)
            self.commit(channel, "已核对备份 " + saved.name)
            return "备份已保存到 " + str(saved), None
        if op == "revert":
            return (self.revert_model() if channel == "model" else self.revert_app()), None
        require(op == "install")
        pin = request.get("digest") or (PIN if channel == "model" else "")
        require(re.fullmatch("[0-9a-f]{64}", pin), "请从独立可信发布说明取得 SHA-256")
        if request.get("file"):
            self.progress("正在读取本机 ZIP")
            raw = read(Path(request["file"]))
        else:
            offer = request.get("offer")
            require(isinstance(offer, dict), "请先检查可用版本")
            self.progress("正在按选定版本下载")
            raw = fetch(channel, offer)
        self.progress("正在核对 SHA-256、格式、用途和版本兼容性")
        return (self.import_model(raw, pin) if channel == "model" else self.install(raw, pin)), None
