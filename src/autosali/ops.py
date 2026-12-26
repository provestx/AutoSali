"""仅本机演练的会话独占、运行心跳、独立离线观察与告警记录。"""

from dataclasses import dataclass
from uuid import uuid4

import psycopg

from .okx.wire import Rejected, now_ms

# 失联的会话不能靠过期时间夺取执行权。释放或 PostgreSQL 确认连接终止后才能接管。
LOCK = 5736114


@dataclass
class Lease:
    conn: psycopg.Connection
    scope: str
    owner: str = ""
    epoch: int = 0

    def __enter__(self):
        if not self.conn.autocommit or self.epoch or not self.scope.startswith("offline-"):
            raise Rejected("只接受独立的离线演练会话")
        if not self.conn.execute(
            "SELECT pg_try_advisory_lock(%s,hashtext(%s))", (LOCK, self.scope)
        ).fetchone()[0]:
            raise Rejected("该演练实例已有持有者")
        try:
            self.owner = uuid4().hex
            self.epoch = self.conn.execute(
                """INSERT INTO leases VALUES (%s,1,%s,%s,false)
              ON CONFLICT(scope) DO UPDATE SET owner=excluded.owner, epoch=leases.epoch+1,
              last_ms=excluded.last_ms,released=false RETURNING epoch""",
                (self.scope, self.owner, now_ms()),
            ).fetchone()[0]
            return self
        except BaseException:
            self._unlock()
            raise

    def heartbeat(self):
        if self.conn.closed or not self.epoch:
            raise Rejected("演练实例已失去独占权")
        count = self.conn.execute(
            """UPDATE leases SET last_ms=%s WHERE scope=%s AND owner=%s
                    AND epoch=%s AND NOT released AND EXISTS(
                    SELECT 1 FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid()
                    AND classid=%s::oid AND objid=hashtext(%s)::oid AND objsubid=2 AND granted)""",
            (now_ms(), self.scope, self.owner, self.epoch, LOCK, self.scope),
        ).rowcount
        if count != 1:
            raise Rejected("演练实例已失去独占权")

    def _unlock(self):
        self.conn.execute("SELECT pg_advisory_unlock(%s,hashtext(%s))", (LOCK, self.scope))
        self.epoch = 0

    def __exit__(self, *exc):
        if self.conn.closed:
            return
        try:
            self.conn.execute(
                "UPDATE leases SET released=true WHERE scope=%s AND owner=%s AND epoch=%s",
                (self.scope, self.owner, self.epoch),
            )
        finally:
            self._unlock()


def observe(conn: psycopg.Connection, scope: str, at: int, threshold_ms: int) -> str:
    if threshold_ms <= 0:
        raise Rejected("离线心跳检查窗口必须大于零")
    with conn.transaction():
        row = conn.execute(
            "SELECT last_ms,released FROM leases WHERE scope=%s", (scope,)
        ).fetchone()
        if not row or row[1] or not 0 <= at - row[0] < threshold_ms:
            conn.execute(
                """INSERT INTO alerts(at_ms,scope,event,state)
                       VALUES (%s,%s,'管理服务心跳中断','open') ON CONFLICT DO NOTHING""",
                (at, scope),
            )
            return "离线待核实"
        conn.execute(
            """UPDATE alerts SET state='resolved'
                   WHERE scope=%s AND event='管理服务心跳中断' AND state='open'""",
            (scope,),
        )
        return "已收到心跳"


def alarm(conn: psycopg.Connection, scope: str, event: str):
    if event not in ("触发熔断", "保护未核实", "异常成交", "行情中断", "时钟异常", "管理服务异常"):
        raise Rejected("事件类型未经过脱敏筛选")
    conn.execute(
        """INSERT INTO alerts(at_ms,scope,event,state)
               VALUES (%s,%s,%s,'open') ON CONFLICT DO NOTHING""",
        (now_ms(), scope, event),
    )
