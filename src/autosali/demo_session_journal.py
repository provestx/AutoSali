"""模拟会话同步落账，不使用离线账本。观察端只读 snapshots 中的 demo_events。

事件的 id、at_ms 使用表中字段。payload 是平铺字典，包含 sessionId、kind、source。
其余字段按事件类型提供，金额与张数为十进制字符串，时间为 UTC 毫秒整数。

session   state, model
decision  decisionId, predictionId, instId, signalAt, generatedAt, model, modelDigest,
          modelSha256, inputStart, inputEnd, inputEndExclusive, inputSha256, targetStart, targetEnd, dataSource,
          predictionKind, probabilityUp, side, reason, referencePx, result
order     instId, clOrdId, ordId, state, side, sz, accFillSz, reduceOnly
fill      instId, clOrdId, ordId, tradeId, side, fillTime, fillSz, fillPx,
          fee, feeCcy, fillPnl, referencePx, slippageBps
account   equity, available, upl, realizedPnl, fees, fundingFee, positions[{instId, pos, avgPx, markPx, upl}]
risk/error reason

modelDigest 为已核验 ZIP 摘要，modelSha256 为包内权重文件的摘要。predictionKind 分为
historical_replay、prospective 和 late，缺证时为空。inputEnd 为末根开盘时刻，
inputEndExclusive 为窗口右界。a13 为只读协议差异，模拟和历史样本均不具备独立资格。
目标区间左闭右开。仅以 bars 的已确认公开小时行情
为真实标签来源。缺失的值留空，任何时候都不把模拟盈亏作为方向标签。
source 为 fixture、local 或 okx_demo。只有实际适配器确认的回执使用 okx_demo。
恢复记录独立使用 demo_checkpoint，含未决委托及账户隔离标志，不供观察端读取。
"""

from time import sleep
from uuid import uuid4

from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from .settings import Rejected

EVENTS = "demo_events"
CHECKPOINT = "demo_checkpoint"
LOCK = 5736155


class LostControl(Rejected):
    """此连接已不能安全写入检查点，也不能通过它再记一条故障记录。"""


class Journal:
    """只在会话专用的自动提交连接上运行，写意图须先于网络操作独立提交。"""

    def __init__(self, conn, account: str, *, fixture: bool):
        self.conn = conn
        self.account = account
        self.fixture = fixture
        self.session_id = uuid4().hex
        self.owned = False

    def _idle(self):
        if (
            self.conn.closed
            or not self.conn.autocommit
            or self.conn.info.transaction_status != TransactionStatus.IDLE
        ):
            raise LostControl("模拟会话须使用独立的自动提交连接")

    def _held(self):
        return self.conn.execute(
            """SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype='advisory'
               AND pid=pg_backend_pid() AND classid=%s::oid AND objid=1
               AND objsubid=2 AND granted)""",
            (LOCK,),
        ).fetchone()[0]

    def acquire(self) -> dict | None:
        self._idle()
        if self.owned or self._held():
            raise Rejected("已有模拟会话在运行")
        # 连接刚断开时服务端可能尚未释放锁。只重查锁，不按等待时长推定已接管。
        for delay in (0, 0.02, 0.05, 0.1):
            if delay:
                sleep(delay)
            if self.conn.execute("SELECT pg_try_advisory_lock(%s,1)", (LOCK,)).fetchone()[0]:
                break
        else:
            raise Rejected("已有模拟会话在运行")
        self.owned = True
        try:
            row = self.conn.execute(
                """SELECT payload FROM snapshots WHERE category=%s
                   AND payload->>'account'=%s ORDER BY id DESC LIMIT 1""",
                (CHECKPOINT, self.account),
            ).fetchone()
            if row is None:
                return None
            checkpoint = row[0]
            if checkpoint["fixture"] is not self.fixture or checkpoint["version"] != 1:
                raise Rejected("模拟会话记录版本或来源异常")
            return checkpoint["state"]
        except BaseException:
            self.release()
            raise

    def release(self):
        if self.owned:
            self.owned = False
            if not self.conn.closed:
                self.conn.execute("SELECT pg_advisory_unlock(%s,1)", (LOCK,))

    def check(self):
        self._idle()
        if not self.owned or not self._held():
            raise LostControl("已失去模拟会话执行权")

    def forecast_exists(self, key):
        self.check()
        return bool(
            self.conn.execute(
                """SELECT 1 FROM snapshots WHERE category=%s AND payload->>'kind'='decision'
            AND payload->>'forecastKeySha256'=%s AND payload->>'source'=%s LIMIT 1""",
                (EVENTS, key, "fixture" if self.fixture else "local"),
            ).fetchone()
        )

    def record(self, at_ms: int, state: dict, *events: dict):
        self.check()
        checkpoint = {
            "version": 1,
            "sessionId": self.session_id,
            "fixture": self.fixture,
            "account": self.account,
            "state": state,
        }
        with self.conn.transaction():
            self.conn.execute("SET LOCAL synchronous_commit=on")
            for data in events:
                event = {**data, "sessionId": self.session_id}
                if self.fixture:
                    event["source"] = "fixture"
                else:
                    event.setdefault("source", "local")
                self.conn.execute(
                    "INSERT INTO snapshots(at_ms,category,payload) VALUES(%s,%s,%s)",
                    (at_ms, EVENTS, Jsonb(event)),
                )
            self.conn.execute(
                "INSERT INTO snapshots(at_ms,category,payload) VALUES(%s,%s,%s)",
                (at_ms, CHECKPOINT, Jsonb(checkpoint)),
            )
