from unittest.mock import MagicMock

import pytest

from autosali.control.practice import SCOPE
from autosali.guard import Mailer, check, pending
from autosali.okx.wire import Rejected, now_ms
from autosali.ops import Lease, alarm


@pytest.mark.postgres
def test_delivery_failure_retry_and_dedup(pg_db):
    db, _, _ = pg_db
    with Lease(db, SCOPE):
        for _ in range(2):
            status = check(db, market=True, timeout=30000, at=now_ms())
            assert status["未解决"] == 1 and status["邮件"] == "未开启"
        alarm(db, SCOPE, "触发熔断")
        captured = []

        def fail(*args):
            raise OSError

        with pytest.raises(OSError):
            pending(db, fail)
        assert pending(db, lambda e, t: captured.append(e)) == 2
        assert captured == ["行情中断", "触发熔断"]
        assert not pending(db, fail)
        with pytest.raises(Rejected):
            alarm(db, SCOPE, "伪造敏感字段")


def test_mail_in_memory_only(monkeypatch):
    smtp = MagicMock()
    transport = smtp.return_value.__enter__.return_value
    transport.send_message.return_value = {}
    monkeypatch.setattr("smtplib.SMTP_SSL", smtp)
    mail = Mailer(
        "offline.invalid", "uid-for-test", "do-not-log", "a@example.invalid", "b@example.invalid"
    )
    mail.send("数据库连接中断", 1798297200000)
    msg = transport.send_message.call_args.args[0]
    assert "数据库连接中断" in msg.get_content()
    assert all(s not in str(msg) + repr(mail) for s in ("do-not-log", "uid-for-test"))
    with pytest.raises(Rejected):
        mail.send("订单详细内容", 1798297200000)
