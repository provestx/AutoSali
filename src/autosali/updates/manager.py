"""本机双通道更新。软件并排安装，模型只切换本机离线副本，安装和重新打开分两次本机请求执行。"""

import fcntl
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, suppress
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
    managed,
    private,
    versions,
    write_marker,
)
from autosali.settings import Rejected
from autosali.store import select_path

from . import deployment, model_library, replay_package, simulation, unified
from .archive import SOFTWARE_PATHS
from .delivery import fetch, verify_model_access
from .incremental import SOURCE, SoftwarePlan, checked_files, software_version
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
from .reads import CHANGED
from .runtime import prepare_release


def atomic(path, data):
    tmp = path.parent / (uuid4().hex + ".pending")
    try:
        with tmp.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def reuse_file(source, dest, data):
    """写时复制或写入已核验的本地字节。绝不使用会连带修改旧版的硬链接。"""
    if sys.platform == "darwin":
        result = subprocess.run(
            ["/bin/cp", "-c", "-X", "-P", source, dest],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            check=False,
        )
        if result.returncode == 0:
            require(not dest.is_symlink())
            return
        dest.unlink(missing_ok=True)
    with dest.open("xb") as out:
        if hasattr(fcntl, "FICLONE"):
            with source.open("rb") as original, suppress(OSError):
                fcntl.ioctl(out, fcntl.FICLONE, original.fileno())
                return
        out.write(data)


def write_files(folder, files, *, prior=None, reused=()):
    for name, data in files.items():
        safe_name(name)
        dest = folder / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        if name in reused:
            require(reused[name] == data, "复用文件与发布清单不符")
            reuse_file(prior / name, dest, data)
        else:
            with dest.open("xb") as f:
                f.write(data)
        dest.chmod(0o700 if name.endswith((".command", ".sh")) else 0o600)


def inventory(root):
    """安装包用文件清单，旧版更新器克隆的目录用受版本控制文件生成同一清单。"""
    require(root.is_dir() and not root.is_symlink(), "找不到先前的完整版本目录")
    sums = root / "SHA256SUMS"
    files = {}
    if sums.is_file():
        return checked_files(root)[0]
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
        raw = json.dumps(state, ensure_ascii=False).encode()
        require(len(raw) <= 131072, "本机更新状态超限，已保留原状态")
        atomic(self.index, raw)
        self.state = state

    def report(self, *, sample=None):
        data = {
            "desktop": managed(self.root),
            "events": self.state.get("events", []),
            "running": connected(self.home),
            "legacy": (self.home / "legacy-storage").is_file(),
            "software": VERSION,
        }
        if self.state.get("unified") not in (None, "disabled"):
            try:
                require(unified.state(self.home) == unified.PACKAGE)
                unified.cached(self.home)
                data["unifiedBuild"] = unified.BUILD
            except (OSError, ValueError):
                data["unifiedDamaged"] = True
        if self.state.get("simulation") is not None:
            try:
                require(
                    data.get("unifiedBuild") == unified.BUILD
                    and simulation.active(self.home) is not None
                )
                data["simulationBuild"] = simulation.BUILD
            except (OSError, ValueError):
                data["simulationDamaged"] = True
        if summary := self.state.get("softwareSummary"):
            data["softwareSummary"] = summary
        for field in ("previousSoftware", "installed"):
            if target := self.state.get(field):
                data[field] = target["version"]
                if field == "installed":
                    data["installedPath"] = target["path"]
                    data["canActivate"] = target.get("managed") is True and version(
                        target["version"]
                    ) > version(VERSION)
        for field in ("model", "previousModel"):
            if token := self.state.get(field):
                try:
                    card, folder = self.load_model(
                        token, sample=sample if field == "model" else None
                    )
                    data[field] = card
                    if field == "model":
                        data["modelPath"] = str(folder / "model.json")
                except Exception:
                    if field == "model" and sample is not None:
                        raise
                    data["damaged"] = True
        data["canRevertModel"] = bool(
            data.get("previousModel")
            or (self.state.get("model") and not self.state.get("previousModel"))
        )
        data["components"] = model_library.report(self.home, self.state)
        data["deployment"] = deployment.report(self)
        data["historical"] = replay_package.report(self)
        if getattr(self, "replay_result", None):
            data["historical"]["example"] = self.replay_result
        return data

    def load_model(self, token, *, sample=None):
        require(re.fullmatch("[0-9a-f]{64}", token))
        folder = private(self.space / "models") / token
        return self.verify_copy(folder, token, sample=sample), folder

    @staticmethod
    def verify_copy(folder, token, *, sample=None):
        require(folder.is_dir() and not folder.is_symlink())
        card, files = model(read(folder / "package.zip"), token, sample=sample)
        for name, buf in files.items():
            require(read(folder / name) == buf, "模型副本发生变化，请重新核对")
        return card

    def import_model(self, raw, pin, *, offer=None):
        card, files = model(raw, pin, offer=offer)
        name = card["manifest"]["version"]
        status = self.report()
        previous = status.get("model")
        if previous:
            require(
                version(name) > version(previous["manifest"]["version"]),
                "当前已安装相同或更新的模型，请使用回退功能切换旧版本",
            )
        elif self.state.get("model"):
            previous = status.get("previousModel")
        root = private(self.space / "models")
        target = root / pin
        reusable = False
        if os.path.lexists(target):
            require(target.is_dir() and not target.is_symlink(), "本机模型目录异常")
            try:
                self.load_model(pin)
                reusable = True
            except (OSError, ValueError):
                # 同摘要历史副本损坏，先完整复验新副本再隔离旧目录。
                pass
        with tempfile.TemporaryDirectory(dir=root) as stage:
            fresh = private(Path(stage) / "model")
            moved = None
            activated = False
            if not reusable:
                self.progress("正在写入并复算保留期历史样本")
                write_files(fresh, {**files, "package.zip": raw})
                self.verify_copy(fresh, pin)
            try:
                if not reusable:
                    if os.path.lexists(target):
                        moved = root / ("damaged-" + uuid4().hex)
                        target.rename(moved)
                    fresh.rename(target)
                    activated = True
                self.commit(
                    "model",
                    f"已校验并导入 ProvMO {name}，仅供离线研究",
                    model=pin,
                    previousModel=previous["digest"]
                    if previous and previous["digest"] != pin
                    else None,
                )
            except BaseException:
                if activated:
                    target.rename(fresh)
                if moved:
                    moved.rename(target)
                raise
        return f"ProvMO {name} 已导入。未启用交易或策略。"

    def revert_model(self):
        previous = self.state.get("previousModel")
        current = self.state.get("model")
        require(previous or current, "没有可回退的模型")
        if previous:
            self.load_model(previous)
        if current and not self.report().get("model"):
            current = None
        self.commit("model", "已切换离线研究副本", model=previous, previousModel=current)
        return "已恢复上一模型" if previous else "已撤销导入，保留本机副本供恢复"

    def software_plan(self):
        """以当前版本和安装时登记的清单为基准，拒绝复用损坏或不属于本版的文件。"""
        try:
            if not (self.root / "SHA256SUMS").is_file():
                return SoftwarePlan(inventory(self.root))
            checksum, files = checked_files(self.root)
            require(software_version(files["pyproject.toml"]) == VERSION)
            require(re.fullmatch(rb"[0-9a-f]{40}\n", files[SOURCE]))
            installed = self.state.get("installed")
            if installed and installed["version"] == VERSION:
                require(installed["hash"] == checksum)
            return SoftwarePlan(checksum, files)
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            return SoftwarePlan()

    def install(self, raw, pin, offer, *, plan=None, for_restart=False):
        release, files = software(raw, pin, VERSION)
        require(
            release == offer["version"]
            and len(raw) == offer["bytes"]
            and files["SOURCE_COMMIT.txt"] == (offer["commit"] + "\n").encode(),
            "软件版本或提交与发布记录不一致",
        )
        installed = self.state.get("installed")
        require(
            not installed or version(installed["version"]) <= version(VERSION),
            "请先打开已安装的新版或回退",
        )
        parent = self.root.parent
        if for_restart:
            require(sys.platform == "darwin", "此入口仅支持本机 Mac")
            parent = versions()
            require(parent.resolve() == parent, "应用目录含链接，未写入")
            parent.parent.parent.mkdir(parents=True, exist_ok=True)
            private(parent.parent)
            private(parent)
        dest = parent / ("AutoSali-" + release)
        require(not os.path.lexists(dest), "目标目录已存在，未覆盖")
        previous = None
        if plan is None or plan.baseline:
            checksum = inventory(self.root)
            require(plan is None or plan.baseline == checksum, "旧版文件已变化，请重新检查版本")
            previous = {"version": VERSION, "path": str(self.root), "hash": checksum}
        else:
            self.progress("旧版未通过校验，已完整下载。保留原目录，不登记异常版本供回退")
        self.progress("正在备份并核对本机数据库")
        saved = snapshot(self.home)
        self.progress("正在写入独立目录并逐文件复验")
        with tempfile.TemporaryDirectory(dir=parent, prefix=".AutoSali-") as stage:
            source = private(Path(stage) / "data")
            write_files(source, files, prior=self.root, reused=plan.reused if plan else ())
            checksum = inventory(source)
            require(checksum == sha(files["SHA256SUMS"]))
            require(not os.path.lexists(dest), "目标目录已存在，未覆盖")
            # 虚拟环境和 Swift 构建记录包含绝对路径。先就位，核验后才原子登记启动目标。
            source.rename(dest)
            try:
                prepare_release(
                    dest, release, self.progress, previous["hash"] if previous else None
                )
                require(inventory(dest) == checksum, "准备期间新版文件变化，未切换启动版本")
                if previous:
                    require(
                        inventory(self.root) == previous["hash"], "准备期间旧版文件变化，请重新检查"
                    )
                record = {"version": release, "path": str(dest), "hash": checksum}
                if for_restart:
                    record["managed"] = True
                self.commit(
                    "software",
                    f"已并排安装 {release} · 备份 {saved.name}",
                    previousSoftware=previous,
                    softwareSummary=None,
                    installed=record,
                )
            except BaseException:
                dest.rename(source)
                raise
        if for_restart:
            return f"已备份并安装 {release}，准备切换。"
        if managed(self.root):
            return f"已安装 {release}。退出后从“应用程序”重新打开 AutoSali 即可。原版本仍保留。"
        return f"已安装 {release}。停止后台后从新目录打开 start.command。原版本仍保留。"

    def _check_rollback(self, db, target_version):
        from autosali.control.demo import _pending

        require(_pending(db) is None, "模拟账户仍有未决检查点，请先用原版本核清回执和余仓")
        for key in ("deployment", "nextDeployment"):
            offer = self.state.get(key)
            if not offer:
                continue
            schema = offer.get("schema") if isinstance(offer, dict) else None
            match = re.fullmatch(r"provmo\.simulation\.bcd\.index\.v([2-5])", schema or "")
            require(match, "无法核实旧版对当前部署的支持")
            floor = "0.6.8" if match[1] == "5" else "0.6.5"
            require(
                version(target_version) >= version(floor),
                "旧版不支持已选部署，请先在模型页确认回退兼容的部署",
            )
        require(
            not self.state.get("followDeployment") or version(target_version) >= version("0.6.8"),
            "旧版不支持权重接续，请先关闭自动接续",
        )

    def revert_app(self):
        target = self.state.get("previousSoftware")
        require(target, "没有已验证的上一版本")
        path = Path(target["path"])
        require(inventory(path) == target["hash"], "上一版本文件变化，已停止回退")
        target_version = target["version"]
        old = target_version == "0.3.0"
        if old:
            require(target["hash"] == LEGACY_PIN)
        else:
            # previousSoftware 的版本参与部署兼容性判断和 release 标记，不能只核对目录摘要。
            require(
                software_version(read(path / "pyproject.toml", 128 * 1024)) == target_version,
                "回退记录与上一版目录的版本不一致，未切换",
            )
        sql = path / "src" / ("autookx" if old else "autosali") / "sql"
        require(
            {p.name: sha(read(p)) for p in sql.glob("*.sql")} == sql_hashes(),
            "数据库结构不同，不能安全回退",
        )
        self.progress("核对迁移记录和上一版文件，保存回退前备份")
        with local_database(self.home, stopped=True) as dsn:
            with psycopg.connect(dsn) as db:
                select_path(db)
                self._check_rollback(db, target_version)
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
        if managed(self.root):
            return "已恢复兼容标记。退出后从“应用程序”重新打开 AutoSali 即可。"
        return "已核对上一版并恢复兼容标记。请从保留目录打开 start.command。"

    def execute(self, request):
        op = request["op"]
        channel = request["channel"]
        require(channel in ("model", "software"))
        if channel == "model" and op in deployment.OPS:
            return deployment.execute(self, request)
        if channel == "model" and op in replay_package.OPS:
            return replay_package.execute(self, request)
        if channel == "model" and op in model_library.OPS:
            return model_library.execute(self, request)
        if channel == "model" and op == "checkSimulation":
            require(set(request) <= {"channel", "op", "confirmed"})
            return simulation.check_update(self)
        if channel == "model" and op in ("installSimulation", "rollbackSimulation"):
            require(request.get("confirmed") is True, "请先确认模型更新")
            fields = {"channel", "op", "confirmed"}
            if op == "installSimulation":
                require(set(request) == fields | {"offer"})
                return simulation.install(self, request["offer"]), None
            require(set(request) == fields)
            return simulation.restore(self), None
        if channel == "model" and op in ("installUnified", "withdrawUnified"):
            if op == "withdrawUnified":
                require(self.state.get("simulation") is None, "请先回退 0.2，再停用双周期。")
            require(
                request.get("confirmed") is True and set(request) == {"channel", "op", "confirmed"}
            )
            return unified.install(self, withdraw=op == "withdrawUnified"), None
        if op == "status":
            return "已核对本机版本", None
        if op == "predict" and channel == "model":
            require(
                self.state.get("model") and self.state["model"] == request.get("digest"),
                "模型已变化，请刷新后重试",
            )
            require(
                isinstance(request.get("sample"), str) and 0 < len(request["sample"]) <= 64,
                "请输入保留期样本标识",
            )
            return "已用本机权重完成离线复算", None
        if op == "verifyAccess" and channel == "model":
            self.progress("正在通过本机授权核对 ProvMO 并试读完整模型，不会安装")
            return verify_model_access(progress=self.progress), None
        if op == "check":
            self.progress("正在核对 GitHub 发布提交和 SHA-256")
            if channel == "software":
                plan = self.software_plan()
                info = fetch(channel, progress=self.progress, plan=plan)
                values = {
                    "softwareOffer": info,
                    "softwareBase": plan.baseline,
                    "softwareSummary": plan.summary,
                }
            else:
                info = fetch(channel, progress=self.progress)
                values = {"modelOffer": info}
            message = "已核对发布来源和摘要 · " + info["version"]
            self.commit(channel, message, **values)
            return message, info
        require(request.get("confirmed") is True, "请先确认本机操作")
        if op == "activate" and channel == "software":
            from .restart import activate

            require(set(request) == {"op", "confirmed", "channel", "target"})
            return activate(self, request["target"]), None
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
                require(
                    answer.get("ok") is True,
                    "暂不能停止，请先核实模拟会话已结束、无未决委托及研究任务",
                )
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
        offer = None
        plan = None
        if request.get("file"):
            require(request.get("offer") is None, "请选择一种安装来源")
            self.progress("正在读取本机 ZIP")
            raw = read(Path(request["file"]))
            if channel == "model" and sha(raw) == PIN:
                pin = PIN
            else:
                offer = self.state.get(channel + "Offer")
                require(isinstance(offer, dict), "本机没有对应的发布摘要，请先联网检查版本")
                pin = offer["digest"]
            require(request.get("digest") in (None, pin), "发布摘要不一致，请重新检查")
        else:
            offer = request.get("offer")
            require(isinstance(offer, dict), "请先检查可用版本")
            pin = offer.get("digest")
            require(
                isinstance(pin, str)
                and re.fullmatch("[0-9a-f]{64}", pin)
                and request.get("digest") in (None, pin),
                "发布摘要缺失或不一致，请重新检查",
            )
            self.progress("正在复核发布提交、下载并自动校验 SHA-256")
            if channel == "software":
                require(version(offer["version"]) > version(VERSION), "已有相同或更高的软件版本")
                require(self.state.get("softwareOffer") == offer, CHANGED)
                installed = self.state.get("installed")
                require(
                    not installed or version(installed["version"]) <= version(VERSION),
                    "请先打开已安装的新版或回退",
                )
                plan = self.software_plan()
                require(
                    "softwareBase" in self.state and self.state["softwareBase"] == plan.baseline,
                    "旧版文件已变化，请重新检查版本",
                )
                raw = fetch(channel, offer, progress=self.progress, plan=plan)
            else:
                raw = fetch(channel, offer, progress=self.progress)
        self.progress("正在核对 SHA-256、格式、用途和版本兼容性")
        if channel == "model":
            return self.import_model(raw, pin, offer=offer), None
        if request.get("restart") is True:
            return self.install(raw, pin, offer, plan=plan, for_restart=True), None
        return self.install(raw, pin, offer, plan=plan), None
