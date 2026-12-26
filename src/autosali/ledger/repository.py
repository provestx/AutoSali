"""逐账户串行化。当前状态、唯一意图与审计同一事务提交，重复事件不执行。"""

from collections.abc import Callable

import msgspec
import psycopg
from psycopg.types.json import Jsonb

from autosali.risk.portfolio import Denied

from .book import Book


def data(obj):
    return msgspec.to_builtins(obj, str_keys=True, order="deterministic")


def load(raw, account: str) -> Book:
    book = msgspec.json.decode(msgspec.json.encode(raw), type=Book)
    if book.account != account:
        raise Denied("账本账户不匹配")
    return book


class Journal:
    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def create(self, initial: Book):
        if initial.orders or initial.positions:
            raise Denied("初始化不能导入未经核对的仓位或订单")
        self.conn.execute(
            "INSERT INTO offline_accounts(account,state) VALUES (%s,%s)",
            (initial.account, Jsonb(data(initial))),
        )

    def read(self, account: str) -> Book:
        row = self.conn.execute(
            "SELECT state FROM offline_accounts WHERE account=%s", (account,)
        ).fetchone()
        if not row:
            raise Denied("找不到指定离线账户")
        return load(row[0], account)

    def apply(
        self,
        account: str,
        event_id: str,
        event_type: str,
        at_ms: int,
        operation: Callable[[Book], None],
    ) -> bool:
        if not event_id or not event_type or at_ms < 0:
            raise Denied("审计记录缺少标识或时间")
        with self.conn.transaction():
            row = self.conn.execute(
                "SELECT state,revision FROM offline_accounts WHERE account=%s FOR UPDATE",
                (account,),
            ).fetchone()
            if not row:
                raise Denied("离线账户未初始化")
            prior = self.conn.execute(
                "SELECT event_type FROM offline_journal WHERE account=%s AND event_id=%s",
                (account, event_id),
            ).fetchone()
            if prior:
                if prior[0] != event_type:
                    raise Denied("事件标识与历史类型冲突")
                return False
            old, revision = row
            book = load(old, account)
            operation(book)
            new = data(book)
            if new["account"] != account or len(book.occupied()) > 5:
                raise Denied("变更越过账户或持仓上限")
            for key, o in book.orders.items():
                if new["orders"][key] == old["orders"].get(key):
                    continue
                self.conn.execute(
                    """INSERT INTO offline_intents VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT(account,client_id) DO UPDATE SET order_data=excluded.order_data""",
                    (
                        account,
                        key,
                        o.version,
                        o.symbol,
                        int(o.side),
                        o.reduce_only,
                        o.signal.close_ms if o.signal else None,
                        Jsonb(new["orders"][key]),
                    ),
                )
            changes = {k: v for k, v in new.items() if old.get(k) != v}
            self.conn.execute(
                "INSERT INTO offline_journal VALUES (%s,%s,%s,%s,%s,%s)",
                (account, revision + 1, event_id, event_type, at_ms, Jsonb(changes)),
            )
            self.conn.execute(
                "UPDATE offline_accounts SET revision=revision+1,state=%s WHERE account=%s",
                (Jsonb(new), account),
            )
        return True
