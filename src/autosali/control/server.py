"""仅所有者可访问的本机 Unix 套接字。公开模式托管独立的模拟专户核验。"""

import asyncio
import json
import os
import secrets
import socket
import stat
import sys
import time
from contextlib import ExitStack
from dataclasses import replace
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from autosali.ledger.repository import Journal
from autosali.okx.demo import DemoError
from autosali.okx.wire import Rejected, now_ms
from autosali.ops import Lease
from autosali.settings import data_home
from autosali.store import MarketStore, database
from autosali.updates.payload import decode, read, sha

from . import demo_equity, flow_check
from .account import AccountView
from .demo import DemoController
from .demo_observe import observe
from .drill import rehearse
from .params import validate
from .practice import SCOPE, initial, scenario
from .readiness import latest, live_ranks, readiness
from .views import snapshot

COMMANDS = {
    "exercise": "载入 100 张委托、60 张成交的构造案例",
    "emergency": "为全部演练持仓生成只减仓退出意图",
    "settle": "仅注入演练成交和零仓核对结果",
    "lock": "注入已冷却六小时的三级演练记录",
    "recover": "确认已复核空仓、无挂单和冷却记录，解除本轮演练锁定",
    "publish": "复制草稿为离线版本，原版演练仓位锁定",
    "rollback": "复制历史参数到新的离线版本",
}


def directory() -> Path:
    folder = data_home()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Rejected("管理目录须为本人所有且权限为 0700")
    return folder


def _read_observation(dsn, schema, req, clock):
    with psycopg.connect(dsn, connect_timeout=2, autocommit=True) as conn:
        conn.read_only = True
        conn.execute(
            psycopg.sql.SQL("SET search_path TO {}").format(psycopg.sql.Identifier(schema))
        )
        return observe(conn, req, clock=clock)


class Control:
    window = None
    instance = None
    flow_task = None
    flow_offer = None

    def window_request(self, req, peer):
        """受管界面仅接受本代窗口及内核报告的同一进程，旧窗退出后不继承写权。"""
        token = req.pop("_window", None)
        if not self.window:
            if token is None:
                return
        elif token is None and req.get("op") in (
            "updateStatus",
            "snapshot",
            "stopForUpdate",
            "stopLocal",
            "demoObserve",
            "demoEquity",
        ):
            return
        elif isinstance(token, str):
            try:
                record = decode(read(self.archive.parent / "run/current-window.json", 1024))
                if sys.platform == "darwin":
                    pid = peer.getsockopt(0, 2)  # SOL_LOCAL / LOCAL_PEERPID
                else:
                    import struct

                    pid = struct.unpack(
                        "3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                    )[0]
                if record == {"instance": self.instance, "pid": pid, "token": token}:
                    return
            except (OSError, ValueError):
                pass
        raise Rejected("窗口与当前后台不匹配，请从原入口重新打开")

    def __init__(self, conn, lease: Lease, reports: Path, archive: Path, *, dsn=None):
        self.dsn = dsn
        self.equity_lock = asyncio.Lock()
        self.observe_lock = asyncio.Lock()
        self.conn = conn
        self.lease = lease
        self.reports = reports
        self.archive = archive
        self.journal = Journal(conn)
        self.stopping = False
        self.managed = False
        self.reopenable = False
        self.account = None
        self.demo = None
        self.challenge = None
        self.task = None
        if not conn.execute("SELECT 1 FROM offline_accounts WHERE account=%s", (SCOPE,)).fetchone():
            self.journal.create(initial())
        conn.execute(
            "UPDATE research_jobs SET state='interrupted',ended_ms=%s WHERE state='running'",
            (now_ms(),),
        )

    def audit(self, action: str, outcome: str):
        self.conn.execute(
            "INSERT INTO control_audit(at_ms,action,outcome) VALUES (%s,%s,%s)",
            (now_ms(), action, outcome),
        )

    def revision(self):
        return self.conn.execute(
            """SELECT revision,(SELECT COALESCE(max(id),0) FROM research_versions)
                                 FROM offline_accounts WHERE account=%s""",
            (SCOPE,),
        ).fetchone()

    def prepare(self, req):
        action = req.get("action")
        ref = req.get("ref")
        if action not in COMMANDS:
            raise Rejected("管理动作不在白名单中")
        detail = COMMANDS[action]
        if action in ("publish", "rollback"):
            if type(ref) is not int or ref <= 0:
                raise Rejected("缺少版本编号")
            source = self.conn.execute(
                "SELECT kind,params FROM research_versions WHERE id=%s", (ref,)
            ).fetchone()
            if not source or (action == "publish") != (source[0] == "draft"):
                raise Rejected("需选择正确的草稿或历史版本")
            p = validate(source[1])
            detail += f" · 来源 #{ref} · 组别 {p['group']} · 评分 {p['score']}"
        elif ref is not None:
            raise Rejected("无需版本编号")
        book = self.journal.read(SCOPE)
        token = secrets.token_urlsafe(32)
        self.challenge = (token, action, ref, self.revision(), time.monotonic() + 60)
        return {
            "token": token,
            "detail": f"本机离线账户 · 持仓 {len(book.positions)} · 待核实 {sum(o.pending for o in book.orders.values())} · 熔断 {book.breaker.level} 级\n{detail}。不会向交易所发送订单。",
        }

    def confirm(self, req):
        challenge, self.challenge = self.challenge, None
        if (
            not challenge
            or req.get("confirmed") is not True
            or not isinstance(req.get("token"), str)
        ):
            raise Rejected("请重新核对操作")
        token, action, ref, revision, deadline = challenge
        if time.monotonic() >= deadline or not secrets.compare_digest(token, req["token"]):
            raise Rejected("确认已过期或不匹配")
        at = now_ms()
        with self.conn.transaction():
            self.lease.heartbeat()
            self.conn.execute(
                "SELECT revision FROM offline_accounts WHERE account=%s FOR UPDATE", (SCOPE,)
            )
            if self.revision() != revision:
                raise Rejected("当前状态已经变化，须重新确认")
            if action in ("publish", "rollback"):
                row = self.conn.execute(
                    """INSERT INTO research_versions(parent,created_ms,kind,params)
                          SELECT id,%s,%s,params FROM research_versions WHERE id=%s RETURNING id,params""",
                    (at, action, ref),
                ).fetchone()
                if not row:
                    raise Rejected("版本来源不可用")

                def change(b):
                    settings = validate(row[1])
                    b.publish(f"离线 #{row[0]}", confirmed=True)
                    b.limits = replace(
                        b.limits, tier=settings["group"][0], max_adds=settings["adds"]
                    )
            else:

                def change(b):
                    scenario(b, action, at)

            self.journal.apply(SCOPE, uuid4().hex, action, at, change)
            self.audit(COMMANDS[action], "已记录，仅离线")
        return {"message": "已写入本机演练记录"}

    def handle(self, req: dict):
        self.lease.heartbeat()
        cmd = req.get("op")
        if cmd == "updateStatus" and req == {"op": "updateStatus"} and self.managed:
            return {
                **(
                    {
                        "window": self.window,
                        "instance": self.instance,
                        "root": sha(os.fsencode(Path.cwd().resolve())),
                    }
                    if self.window and self.account is None
                    else {}
                ),
                "version": version("autosali"),
                "reopenable": self.reopenable and not self.stopping and self.account is None,
                "stopping": self.stopping,
            }
        if self.stopping and cmd not in ("snapshot", "stopLocal"):
            raise Rejected("后台正在退出，请稍后重试")
        if cmd == "stopForUpdate":
            if (
                not self.managed
                or self.account is not None
                or self.demo is None
                or req != {"op": "stopForUpdate", "confirmed": True, "version": version("autosali")}
                or req.get("confirmed") is not True
            ):
                raise Rejected("后台版本或运行模式不符，未停止服务")
            if self.task and not self.task.done():
                return {"blocked": "research"}
            if not self.demo.can_restart():
                return {"blocked": "session"}
            self.stopping = True
            return {"stopping": True}
        if isinstance(cmd, str) and cmd.startswith("demo"):
            if self.demo is None or self.account is not None or not self.managed or self.stopping:
                raise DemoError("conflict", "此启动模式不接受模拟会话操作")
            if cmd == "demoObserve":
                return {"observation": observe(self.conn, req, clock=self.demo.session.timeline_ms)}
            return self.demo.accept(req)
        if cmd == "snapshot":
            if set(req) != {"op"}:
                raise Rejected("快照不接受其他参数")
            data = snapshot(MarketStore(self.conn), self.reports, self.journal.read(SCOPE))
            if self.demo is not None:
                data["demo"] = self.demo.snapshot()
            data["account"] = self.account.public_view() if self.account else None
            data["accountVerified"] = data["account"] is not None
            data["accountRequested"] = self.account is not None
            data["board"] = live_ranks(
                data,
                (latest(self.conn, "公开巡检") or {}).get("摘要"),
                latest(self.conn, "小时观察"),
            )
            data["drill"] = latest(self.conn, "发单演练")
            data["researchAvailable"] = (self.archive / "parquet" / "summary.json").is_file()
            note = getattr(self.account, "note", "未连接，运行 API 配置向导后用专户只读模式启动")
            data["checks"] = readiness(data, note)
            return {"data": data}
        if cmd == "stopLocal":
            if "instance" in req:
                if not self.window or not self.instance or req["instance"] != self.instance:
                    raise Rejected("仅允许原窗口管理器请求本轮后台停止")
                req = {k: v for k, v in req.items() if k != "instance"}
            if (
                not self.managed
                or req != {"op": "stopLocal", "confirmed": True}
                or req.get("confirmed") is not True
            ):
                raise Rejected("停止请求不属于本机套件")
            if self.task and not self.task.done():
                raise Rejected("研究任务尚在运行，完成后再停止")
            if self.demo is not None and not self.demo.can_restart():
                raise Rejected(
                    "模拟会话、余仓或未决委托尚未核清，后台继续守护。请先在会话页结束并核实。"
                )
            self.stopping = True
            return {"message": "正在停止本机套件"}
        if cmd == "drill":
            if set(req) != {"op"}:
                raise Rejected("演练不接受自定义仓位或账户")
            rehearse(self.conn)
            self.audit("双向发单演练", "仅离线，两侧均已对账")
            return {"message": "多空演练通过，未发送交易所订单"}
        if cmd == "prepare":
            return self.prepare(req)
        if cmd == "confirm":
            return self.confirm(req)
        if cmd == "save":
            params = validate(req.get("params"))
            with self.conn.transaction():
                self.conn.execute(
                    """INSERT INTO research_versions(created_ms,kind,params) VALUES (%s,'draft',%s)""",
                    (now_ms(), Jsonb(params)),
                )
                self.audit("保存研究草稿", "仅离线")
            return {"message": "已保存草稿"}
        if cmd == "run":
            if self.task and not self.task.done():
                raise Rejected("上一项研究仍在运行")
            params = validate(req.get("params"))
            if not (self.archive / "parquet" / "summary.json").is_file():
                raise Rejected("缺少已校验的归档，请先完成历史采集和整理")
            row = self.conn.execute(
                """INSERT INTO research_jobs(created_ms,params,state) VALUES (%s,%s,'running') RETURNING id""",
                (now_ms(), Jsonb(params)),
            ).fetchone()
            self.task = asyncio.create_task(self.run_job(row[0], params, req.get("grid") is True))
            self.audit("后台回测", "开始，仅前段样本")
            return {"message": "回测已提交至独立进程"}
        raise Rejected("未知管理命令")

    async def run_job(self, key, params, grid):
        proc = None
        result = None
        state = "failed"
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-I",
                "-m",
                "autosali.control.worker",
                env={
                    "AUTOSALI_ARCHIVE": str(self.archive.resolve()),
                    "POLARS_MAX_THREADS": "2",
                    "OPENBLAS_NUM_THREADS": "1",
                    "PATH": os.defpath,
                },
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            output, _ = await proc.communicate(
                json.dumps({"params": params, "grid": grid}).encode()
            )
            if proc.returncode == 0:
                result = json.loads(output)
                state = "complete"
        except asyncio.CancelledError:
            state = "interrupted"
            if proc and proc.returncode is None:
                proc.terminate()
                await proc.wait()
            raise
        except (ValueError, OSError):
            state = "failed"
        finally:
            self.lease.heartbeat()
            self.conn.execute(
                "UPDATE research_jobs SET state=%s,ended_ms=%s,result=%s WHERE id=%s",
                (state, now_ms(), Jsonb(result) if result else None, key),
            )
            self.audit(
                "后台回测",
                {
                    "complete": "已完成",
                    "failed": "失败，核查研究缓存与依赖",
                    "interrupted": "已中断",
                }[state],
            )

    async def check_flow(self, req, window):
        if not self.managed or self.account is not None or self.demo is None or self.stopping:
            raise flow_check.Failure("flowUnavailable")
        if self.flow_task is not None:
            raise flow_check.Failure("flowBusy")
        install = None
        lookup = None
        if req.get("op") == "checkFlow" and set(req) == {"op", "lookup", "version"}:
            lookup = req["lookup"], req["version"]
            if not flow_check.valid_lookup(*lookup):
                raise flow_check.Failure("flowChanged")
        elif req != {"op": "checkFlow"}:
            # 写操作必须来自通过内核 PID 核对的同一代窗口，且只确认刚核验的未安装项。
            if not self.window or not window or not self.flow_offer:
                raise flow_check.Failure("flowChanged")
            prior, install = self.flow_offer
            if (
                prior != window
                or req.get("confirmed") is not True
                or req
                != {
                    "op": "installFlowOperators",
                    "confirmed": True,
                    "commit": install["commit"],
                    "manifest": install["manifest"],
                }
            ):
                raise flow_check.Failure("flowChanged")
        self.flow_offer = None
        self.lease.heartbeat()
        self.flow_task = asyncio.create_task(
            flow_check.run(install, lookup=lookup) if lookup else flow_check.run(install)
        )
        try:
            result = await self.flow_task
        finally:
            self.flow_task = None
        if self.stopping:
            raise flow_check.Failure("flowUnavailable")
        if not lookup and not result["flow"]["operators"] and window:
            self.flow_offer = (window, result["flow"])
        return result

    async def observation(self, req):
        async with self.observe_lock:
            if (
                not self.dsn
                or not self.managed
                or self.account is not None
                or self.demo is None
                or self.stopping
            ):
                raise Rejected("模拟会话观察不可用")
            self.lease.heartbeat()
            schema = self.conn.execute("SELECT current_schema()").fetchone()[0]
            result = await asyncio.to_thread(
                _read_observation, self.dsn, schema, req, self.demo.session.timeline_ms
            )
            if self.stopping:
                raise Rejected("后台正在退出，请稍后重试")
            return {"observation": result}

    async def equity(self, req):
        async with self.equity_lock:
            if (
                not self.dsn
                or self.demo is None
                or self.account is not None
                or not self.managed
                or self.stopping
            ):
                raise Rejected("模拟会话权益不可用")
            self.lease.heartbeat()
            anchor = demo_equity.anchor(req, self.demo.snapshot())
            schema = self.conn.execute("SELECT current_schema()").fetchone()[0]
            history = await asyncio.to_thread(
                demo_equity.read_history, self.dsn, schema, req, anchor
            )
            if self.stopping or demo_equity.anchor(req, self.demo.snapshot()) != anchor:
                raise Rejected("模拟会话已变化")
            return {"history": history}

    async def client(self, reader, writer):
        try:
            try:
                line = await asyncio.wait_for(reader.readline(), 5)
                if not line.endswith(b"\n") or len(line) > 8192:
                    raise Rejected("管理请求过长或不完整")
                req = decode(line)
                if not isinstance(req, dict):
                    raise Rejected("管理请求格式异常")
                window = req.get("_window")
                self.window_request(req, writer.get_extra_info("socket"))
                if req.get("op") == "demoObserver":
                    from ..market_observer import dispatch

                    data = dispatch(self, req, window)
                elif req.get("op") == "demoModules":
                    from .demo_modules import dispatch

                    data = await dispatch(self, req, window, writer.get_extra_info("socket"))
                elif req.get("op") == "modeParts":
                    from .mode_parts import dispatch

                    data = await dispatch(self, req, window, writer.get_extra_info("socket"))
                elif req.get("op") in ("checkFlow", "installFlowOperators"):
                    data = await self.check_flow(req, window)
                elif req.get("op") == "demoObserve":
                    data = await self.observation(req)
                elif req.get("op") == "demoEquity":
                    data = await self.equity(req)
                else:
                    data = self.handle(req)
                reply = {"ok": True, **data}
            except flow_check.Failure as exc:
                reply = {"ok": False, "kind": exc.kind, "message": str(exc)}
            except DemoError as exc:
                reply = {"ok": False, "kind": exc.kind, "message": "请核对模拟盘配置和会话状态"}
            except Rejected as exc:
                reply = {"ok": False, "message": str(exc)}
            except (
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                OSError,
                psycopg.Error,
                RecursionError,
            ):
                reply = {"ok": False, "message": "无法完成，检查账本状态、运行日志与连接"}
            finally:
                line = req = None
            writer.write(json.dumps(reply, ensure_ascii=False, allow_nan=False).encode() + b"\n")
            await asyncio.wait_for(writer.drain(), 5)
        finally:
            writer.close()
            await writer.wait_closed()


async def serve(
    dsn: str,
    archive: Path,
    reports: Path,
    *,
    keys=None,
    managed=False,
    reopenable=False,
    window=None,
):
    path = directory() / "control.sock"
    with database(dsn) as conn, Lease(conn, SCOPE) as lease, ExitStack() as stack:
        control = Control(conn, lease, reports, archive, dsn=dsn)
        if window:
            if not managed or keys is not None or window not in ("desktop", "standalone"):
                raise Rejected("本机窗口模式不受支持")
            control.window = window
            control.instance = uuid4().hex
        control.managed = managed
        control.reopenable = reopenable
        if path.exists() or path.is_symlink():
            if path.is_symlink() or not path.is_socket():
                raise Rejected("控制路径已有非套接字文件")
            try:
                _, writer = await asyncio.open_unix_connection(path)
            except ConnectionRefusedError:
                path.unlink()
            else:
                writer.close()
                await writer.wait_closed()
                raise Rejected("本机已有管理服务")
        server = await asyncio.start_unix_server(control.client, path, limit=8192)
        path.chmod(0o600)
        account_task = None
        if keys is not None:
            control.account = AccountView(keys)
            account_task = asyncio.create_task(control.account.run())
        try:
            async with server:
                if managed and keys is None:
                    control.demo = DemoController(stack.enter_context(database(dsn)), path.parent)
                while not control.stopping:
                    lease.heartbeat()
                    await asyncio.sleep(1)
        finally:
            control.stopping = True
            path.unlink(missing_ok=True)
            if control.flow_task and not control.flow_task.done():
                control.flow_task.cancel()
                await asyncio.gather(control.flow_task, return_exceptions=True)
            if control.demo:
                await control.demo.close()
            if account_task:
                account_task.cancel()
                await asyncio.gather(account_task, return_exceptions=True)
            if control.task:
                control.task.cancel()
                await asyncio.gather(control.task, return_exceptions=True)
