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

import re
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
        self.previous_id = None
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
            self.previous_id = checkpoint.get("sessionId")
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

    def resume_flat(self, contract, model, now):
        """仅恢复同一已验证账户中未结束的实验记录。绝不恢复执行许可或原入场计划。"""
        self.check()
        sid = self.previous_id
        if not isinstance(sid, str) or not re.fullmatch("[a-f0-9]{32}", sid):
            return {}
        session = self.conn.execute(
            """SELECT payload FROM snapshots WHERE category=%s AND payload->>'sessionId'=%s
               AND payload->>'kind'='session' ORDER BY id DESC LIMIT 1""",
            (EVENTS, sid),
        ).fetchone()
        if not session:
            return {}
        run = session[0]
        start = run.get("startedAt")
        if (
            run.get("state") not in ("running", "paused")
            or run.get("model") != model
            or run.get("source") != ("fixture" if self.fixture else "local")
            or run.get("experimentSha256") != contract
            or type(start) is not int
            or not 0 < start <= now
        ):
            return {}
        # 旧版已在每次资金快照记录启动时间和首笔基准。没有服务器时钟证据时不推测账单边界。
        query = """SELECT payload FROM snapshots WHERE category=%s AND payload->>'sessionId'=%s
              AND payload->>'kind'='account' AND payload->>'startedAt'=%s AND payload->>'source'=%s"""
        args = (EVENTS, sid, str(start), "fixture" if self.fixture else "okx_demo")
        first = self.conn.execute(query + " ORDER BY id ASC LIMIT 1", args).fetchone()
        if not first:
            return {}
        recent = self.conn.execute(query + " ORDER BY id DESC LIMIT 240", args).fetchall()
        series = {r["sampledAt"]: r["equity"] for (r,) in reversed(recent)}
        if not start <= first[0]["sampledAt"] <= max(series) <= now:
            raise Rejected("历史快照时钟异常，不能覆盖原会话")
        self.session_id = sid
        return {
            "startedAt": start,
            "experiment": True,
            "model": model,
            "series": [{"at": stamp, "equity": equity} for stamp, equity in series.items()],
            "baseline": {
                "at": first[0]["sampledAt"],
                "equity": first[0]["equity"],
                "serverAt": first[0].get("baselineServerAt"),
            },
        }

    def due_three(self, symbol, digest, anchor):
        self.check()
        return [
            r[0]
            for r in self.conn.execute(
                """
          SELECT d.payload FROM snapshots d WHERE category=%s AND payload->>'sessionId'=%s
          AND payload->>'predictionKind'='three_minute' AND payload->>'instId'=%s
          AND payload->>'modelDigest'=%s AND payload->'targetEnd'<=to_jsonb(%s::bigint)
          AND NOT EXISTS (SELECT 1 FROM snapshots l WHERE l.category=d.category
            AND l.payload->>'sessionId'=d.payload->>'sessionId'
            AND l.payload->>'predictionKind'='three_minute_label'
            AND l.payload->>'forecastKeySha256'=d.payload->>'forecastKeySha256')
          ORDER BY d.id DESC LIMIT 32""",
                (EVENTS, self.session_id, symbol, digest, anchor),
            )
        ]

    def last_three(self, symbol, digest):
        self.check()
        row = self.conn.execute(
            """
            SELECT payload FROM snapshots WHERE category=%s AND payload->>'kind'='risk'
            AND payload->>'predictionKind'='three_minute' AND payload->>'instId'=%s
            AND payload->>'source'=%s AND payload->>'modelDigest'=%s
            ORDER BY id DESC LIMIT 1""",
            (EVENTS, symbol, "fixture" if self.fixture else "local", digest),
        ).fetchone()
        return row[0] if row else None

    def forecast(self, key, *, shadow):
        """只取本地公开行情的模型输出。恢复时不按预测重建计划或订单。"""
        self.check()
        row = self.conn.execute(
            """SELECT payload FROM snapshots WHERE category=%s AND payload->>'kind'=%s
               AND payload->>'forecastKeySha256'=%s AND payload->>'source'=%s
               AND payload->>'predictionKind'=%s ORDER BY id DESC LIMIT 1""",
            (
                EVENTS,
                "risk" if shadow else "decision",
                key,
                "fixture" if self.fixture else "local",
                "hourly_shadow" if shadow else "prospective",
            ),
        ).fetchone()
        return row[0] if row else None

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
