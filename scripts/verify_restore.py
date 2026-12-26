"""对还原库执行只读一致性核对。禁止在此处调用自动迁移、恢复执行权或填补状态。"""

import json

import psycopg

from autosali.ledger.repository import load
from autosali.okx.wire import Rejected
from autosali.settings import setting
from autosali.store import select_path


def verify(dsn: str) -> dict:
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        select_path(conn)
        count = conn.execute("SELECT count(*) FROM bars").fetchone()[0]
        pending = position_count = 0
        accounts = conn.execute("SELECT account,state,revision FROM offline_accounts").fetchall()
        for account, state, revision in accounts:
            book = load(state, account)
            history = conn.execute(
                "SELECT revision FROM offline_journal WHERE account=%s ORDER BY revision",
                (account,),
            ).fetchall()
            if [row[0] for row in history] != list(range(1, revision + 1)):
                raise Rejected("离线审计序列不连续")
            intents = dict(
                conn.execute(
                    "SELECT client_id, order_data FROM offline_intents WHERE account=%s", (account,)
                )
            )
            if intents != state["orders"] or len(book.occupied()) > 5:
                raise Rejected("意图或名额与账本不符")
            position_count += len(book.positions)
            pending += sum(o.pending for o in book.orders.values())
        return {
            "检查方式": "只读一致性核对",
            "已确认行情": count,
            "离线账本数": len(accounts),
            "待核实委托": pending,
            "持仓记录数": position_count,
            "取得执行权": False,
            "允许新增风险": False,
            "用户仍须核对交易所": True,
        }


if __name__ == "__main__":
    print(json.dumps(verify(setting("AUTOSALI_RESTORE_DSN", "")), ensure_ascii=False, indent=2))
