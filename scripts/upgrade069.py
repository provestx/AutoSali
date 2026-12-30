"""由完整包的 recover-window.sh 在原版运行环境调用。只重开窗口或并排安装，永不切换。"""

import os
import runpy
import sys
from pathlib import Path

import psycopg

from autosali import local
from autosali.control.demo import _pending
from autosali.demo_session_journal import CHECKPOINT, EVENTS
from autosali.settings import Rejected, data_home
from autosali.store import select_path
from autosali.updates.manager import Manager, inventory, local_database
from autosali.updates.payload import read, require

OLD_MANIFEST = "48ab0722235cba6aefa7ca04f2275e25a2b0c9adfc2f3487241c5dff1bd60494"
BASE = "cb3345368872f3c3baa0a5d4147c790c988905a2"
REFUSE = "原场次、持仓或委托仍需核查。请从原版完成收尾并核实，未安装或切换。"


def offline(home):
    require(
        not any(os.path.lexists(home / p) for p in ("control.sock", "pg16/postmaster.pid")),
        "原后台仍在运行或退出，未安装。稍后重新运行本入口。",
    )
    with local_database(home, stopped=True) as dsn, psycopg.connect(dsn) as db:
        db.read_only = True
        select_path(db)
        require(_pending(db) is None, REFUSE)
        # 正在运行的空仓也可能没有未决记录。还需最后一条会话事件证实已结束。
        for sid, state in db.execute(
            """SELECT DISTINCT ON (payload->>'account') payload->>'sessionId',payload->'state'
               FROM snapshots WHERE category=%s AND payload->'fixture'='false'::jsonb
               ORDER BY payload->>'account',id DESC""",
            (CHECKPOINT,),
        ).fetchall():
            last = db.execute(
                """SELECT payload FROM snapshots WHERE category=%s AND payload->>'sessionId'=%s
                   AND payload->>'kind'='session' ORDER BY id DESC LIMIT 1""",
                (EVENTS, sid),
            ).fetchone()
            require(
                last
                and last[0].get("source") == "local"
                and last[0].get("state") == "ended"
                and not state.get("reviewRequired"),
                REFUSE,
            )


def main():
    old = Path.cwd()
    new = Path(__file__).resolve().parents[1]
    require(local.VERSION == "0.6.9" and Path(local.__file__).resolve().is_relative_to(old))
    require(
        inventory(old) == OLD_MANIFEST and read(old / "SOURCE_COMMIT.txt").strip() == BASE.encode()
    )
    home = data_home()
    require(home.is_dir() and home.resolve() == home and local.private(home) == home)
    require(read(home / "release", 64).strip() == b"0.6.9", "原数据库版本不符，未操作。")
    if os.path.lexists(home / "control.sock"):
        # 不占用更新锁，不阻止原服务正常收尾。
        runpy.run_path(str(new / "scripts/reopen069.py"), run_name="__main__")
        return
    with local.exclusive(home, "update.lock"):
        offline(home)
        manager = Manager(home, old, print)
        _, offer = manager.execute({"op": "check", "channel": "software"})
        require(
            offer["version"] == "0.6.10"
            and offer["commit"] == read(new / "SOURCE_COMMIT.txt", 64).decode().strip(),
            "签名主线与本包来源不符，未安装。",
        )
        print("已核对旧版、离线检查点和签名发布 0.6.10", offer["commit"], offer["digest"])
        if (
            input("请先确认模拟专户已无持仓和挂单。输入 INSTALL 备份并并排安装，不自动启动  ")
            != "INSTALL"
        ):
            return
        offline(home)
        result, _ = manager.execute(
            {"op": "install", "channel": "software", "offer": offer, "confirmed": True}
        )
        print(result)
        print("核实原后台已退出后再打开", manager.state["installed"]["path"] + "/start.command")


if __name__ == "__main__":
    try:
        main()
    except Rejected as exc:
        print("操作中止 ·", exc, file=sys.stderr)
        raise SystemExit(1) from None
    except Exception:  # noqa: BLE001  不输出账户数据、数据库路径或第三方异常
        print("无法核实原后台、原版文件或更新状态。未自动启动。", file=sys.stderr)
        raise SystemExit(1) from None
