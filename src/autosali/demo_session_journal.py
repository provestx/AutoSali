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
        self.feature = None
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

    def previous_ended(self):
        """只认当前专户上次检查点对应的最终会话事件，不按时间间隔推定已结束。"""
        self.check()
        sid = self.previous_id
        if (
            not isinstance(sid, str)
            or not re.fullmatch("[a-f0-9]{32}", sid)
            or sid == self.session_id
        ):
            return False
        row = self.conn.execute(
            """SELECT payload FROM snapshots WHERE category=%s
               AND payload->>'sessionId'=%s AND payload->>'kind'='session'
               ORDER BY id DESC LIMIT 1""",
            (EVENTS, sid),
        ).fetchone()
        return bool(
            row
            and row[0].get("state") == "ended"
            and row[0].get("source") == ("fixture" if self.fixture else "local")
        )

    def resume_closing(self, now):
        """旧版收尾只接续同一专户的原编号，不恢复旧策略、入场计划或执行权。"""
        self.check()
        sid = self.previous_id
        if not isinstance(sid, str) or not re.fullmatch("[a-f0-9]{32}", sid):
            raise Rejected("原收尾编号未核实")
        last = self.conn.execute(
            """SELECT payload FROM snapshots WHERE category=%s
            AND payload->>'sessionId'=%s AND payload->>'kind'='session'
            ORDER BY id DESC LIMIT 1""",
            (EVENTS, sid),
        ).fetchone()
        if (
            not last
            or last[0].get("state") != "finishing"
            or last[0].get("source") != ("fixture" if self.fixture else "local")
        ):
            raise Rejected("原收尾记录未核实")
        start = last[0].get("startedAt")
        if start is not None and (type(start) is not int or not 0 < start <= now):
            raise Rejected("原收尾时间无效")
        self.session_id = sid
        return {"startedAt": start, **(self._timeline(sid, start, now) if start else {})}

    def resume_flat(self, contract, model, now, *, portfolio=False, pair_record=None):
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
        states = {"running", "paused"}
        if portfolio or isinstance(contract, tuple):
            # 三分钟空仓时也可能中断在阻断或重连阶段。只恢复记录，不恢复授权。
            states.update(("blocked", "recovering"))
        if portfolio:
            states.add("finishing")
        matches = run.get("model") == model
        if portfolio and pair_record and pair_record.get("pair"):
            # 仅兼容候选版曾把展示名称写进 model 的情况。绝不修改旧事件。
            from . import demo_fifteen
            from .demo_pair import identity
            from .strategies.contract import encode
            from .updates.payload import sha

            frozen = identity(pair_record)
            version = frozen["pairVersion"]
            if (
                model != demo_fifteen.MODEL
                or run.get("horizon_seconds") != 900
                or run.get("modelDigest") != frozen["pairManifest"]
                or run.get("intentRecordDigest") != sha(encode(pair_record))
                or run.get("pairVersion", version) != version
            ):
                return {}
            matches = matches or run.get("model") == "ProvMO " + version
        if (
            run.get("state") not in states
            or not matches
            or run.get("source") != ("fixture" if self.fixture else "local")
            or run.get("experimentSha256")
            not in (contract if isinstance(contract, tuple) else (contract,))
            or type(start) is not int
            or not 0 < start <= now
        ):
            return {}
        timeline = self._timeline(sid, start, now)
        if not timeline:
            return {}
        self.session_id = sid
        return {
            **(
                {
                    "runContract": run["experimentSha256"],
                    **(
                        {
                            "fifteenDigest": run.get("modelDigest"),
                            "intentRecordDigest": run.get("intentRecordDigest"),
                        }
                        if run.get("horizon_seconds") == 900
                        else {}
                    ),
                    "runStrategy": run.get("strategySha256"),
                    "runLimit": run.get("strategyLimit"),
                    "featureSha256": run.get("featureSha256"),
                    "reviewSha256": run.get("reviewSha256"),
                    "fullBudget": run.get("fullBudget", False),
                    "notionalPercent": run.get("notionalPercent", 0),
                    "sizingSha256": run.get("sizingSha256"),
                }
                if isinstance(contract, tuple)
                else {}
            ),
            "startedAt": start,
            "experiment": True,
            "model": model,
            **timeline,
        }

    def _timeline(self, sid, start, now):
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
        return {
            "series": [{"at": stamp, "equity": equity} for stamp, equity in series.items()],
            "baseline": {
                "at": first[0]["sampledAt"],
                "equity": first[0]["equity"],
                "serverAt": first[0].get("baselineServerAt"),
            },
        }

    def three_history(self, at):
        """只取本场预测与标签，重启沿用原场编号。研究摘要仍按输入窗口跨场去重。"""
        from .demo_three import BAR, COUNT, PIN, STEP

        self.check()
        rows = self.conn.execute(
            """SELECT payload FROM snapshots WHERE category=%s AND at_ms>=%s
            AND payload->>'sessionId'=%s
            AND payload->>'source'=%s AND payload->>'modelDigest'=%s
            AND COALESCE(payload->>'featureSha256','')=%s
            AND payload->>'predictionKind' IN ('three_minute','three_minute_label')
            ORDER BY id DESC""",
            (
                EVENTS,
                at - COUNT * BAR - STEP,
                self.session_id,
                "fixture" if self.fixture else "local",
                PIN,
                self.feature or "",
            ),
        )
        recent, due, labeled = {}, {}, set()
        for (row,) in rows:
            symbol, key = row["instId"], row["forecastKeySha256"]
            if row["predictionKind"] == "three_minute_label":
                labeled.add(key)
            else:
                if row["generatedAt"] > at:
                    raise Rejected("上次记录晚于当前时钟")
                recent.setdefault(symbol, row)
                if row["sessionId"] == self.session_id and key not in labeled:
                    due.setdefault(symbol, []).append(row)
        return recent, due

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

    def record_incident(self, row):
        """失权期间禁止写入。仅重新获得原账户执行权后补入原会话，不覆盖检查点。"""
        self.check()
        event = {
            "sessionId": self.previous_id,
            "source": "fixture" if self.fixture else "local",
            "kind": "error",
            "reason": "曾失去账本连接或执行权，已停止执行。",
            **row,
        }
        self.conn.execute(
            "INSERT INTO snapshots(at_ms,category,payload) VALUES(%s,%s,%s)",
            (row["faultLast"], EVENTS, Jsonb(event)),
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
