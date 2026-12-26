"""独立守护进程。默认只记本地事件，邮件通道必须由操作者显式开启。"""

import smtplib
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass
from email.message import EmailMessage

import psycopg

from autosali.settings import group

from .control.practice import SCOPE
from .okx.wire import Rejected, iso_utc, now_ms
from .ops import alarm, observe
from .store import database

EVENTS = {
    "管理服务心跳中断",
    "触发熔断",
    "保护未核实",
    "异常成交",
    "行情中断",
    "时钟异常",
    "管理服务异常",
    "数据库连接中断",
}


@dataclass(repr=False, frozen=True)
class Mailer:
    host: str
    user: str
    password: str
    sender: str
    recipient: str
    port: int = 465

    @classmethod
    def configured(cls):
        parts = ("HOST", "USER", "PASSWORD", "FROM", "TO")
        values = group("SMTP_", (*parts, "PORT"))
        fields = [values.get(x, "") for x in parts]
        if not all(v and v.isprintable() for v in fields) or any("," in v for v in fields[-2:]):
            raise Rejected("邮件通道缺少必要配置或存在多个收件人")
        return cls(*fields, port=int(values.get("PORT", "465")))

    def send(self, event: str, stamp: int):
        if event not in EVENTS:
            raise Rejected("未识别的告警类型")
        message = EmailMessage()
        message["From"] = self.sender
        message["To"] = self.recipient
        message["Subject"] = "AutoSali · 本机演练 · " + event
        message.set_content(
            f"环境  本机离线演练\n时间  {iso_utc(stamp)}\n事件  {event}\n处置  维持禁止下单\n请核查服务、账户及现存保护。"
        )
        with smtplib.SMTP_SSL(
            self.host, self.port, timeout=8, context=ssl.create_default_context()
        ) as server:
            server.login(self.user, self.password)
            if server.send_message(message, from_addr=self.sender, to_addrs=[self.recipient]):
                raise Rejected("邮件未被服务器接受")


def pending(conn, send: Callable[[str, int], None]) -> int:
    count = 0
    while True:
        with conn.transaction():
            row = conn.execute("""SELECT id,event,at_ms FROM alerts
               WHERE state='open' AND mailed_ms IS NULL ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED""").fetchone()
            if not row:
                return count
            key, event, stamp = row
            if event not in EVENTS:
                raise Rejected("未知告警不可投递")
            send(event, stamp)
            conn.execute("UPDATE alerts SET mailed_ms=%s WHERE id=%s", (now_ms(), key))
            count += 1


def check(conn, *, market: bool, timeout: int, at: int, send=None) -> dict:
    service = observe(conn, SCOPE, at, timeout)
    result = {"管理服务": service, "行情": "未要求", "邮件": "未开启"}
    if market:
        row = conn.execute("""SELECT at_ms,payload FROM snapshots
               WHERE category='行情心跳' ORDER BY at_ms DESC,id DESC LIMIT 1""").fetchone()
        last = conn.execute("""SELECT at_ms,status FROM feed_events WHERE stream='market'
                 ORDER BY id DESC LIMIT 1""").fetchone()
        if (
            not row
            or not 0 <= at - row[0] < timeout
            or row[1].get("行情检查") != "已收到全部频道"
            or last
            and last[0] >= row[0]
            and last[1] == "已停止"
        ):
            alarm(conn, SCOPE, "行情中断")
            result["行情"] = "待核实"
        else:
            conn.execute(
                "UPDATE alerts SET state='resolved' WHERE scope=%s AND event='行情中断' AND state='open'",
                (SCOPE,),
            )
            result["行情"] = "收到心跳"
    if send:
        result["邮件"] = f"本次服务器已接受 {pending(conn, send)} 条"
    result["未解决"] = conn.execute("SELECT count(*) FROM alerts WHERE state='open'").fetchone()[0]
    return result


def guard(dsn: str, *, market=False, deliver=False, once=False, seconds=30, show=print) -> int:
    if seconds < 1:
        raise Rejected("心跳阈值须为正秒数")
    sender = Mailer.configured().send if deliver else None
    reported = False
    while True:
        try:
            with database(dsn) as conn:
                status = check(
                    conn, market=market, timeout=1000 * seconds, at=now_ms(), send=sender
                )
            reported = False
            show(status)
            if once:
                return int(bool(status["未解决"]))
        except psycopg.Error:
            show({"告警": "数据库连接中断，交易能力保持禁用"})
            if sender and not reported:
                try:
                    sender("数据库连接中断", now_ms())
                    reported = True
                except (smtplib.SMTPException, OSError, Rejected):
                    show({"告警": "邮件失败，等待重试"})
            if once:
                return 1
        except (smtplib.SMTPException, OSError, Rejected):
            show({"告警": "投递或状态检查失败，保留未解决事件"})
            if once:
                return 1
        time.sleep(min(10, seconds))
