"""只使用本机测试库和构造行情，标签严格来自公开成交小时线。"""

from decimal import Decimal as D

import pytest

from autosali import demo_session_labels as labels
from autosali.demo_session_journal import EVENTS
from autosali.demo_session_signal import Forecast
from autosali.market import DAY, HOUR
from autosali.models import Candle
from autosali.store import MarketStore

pytestmark = pytest.mark.postgres
T = 20_000 * DAY
BTC = "BTC-USDT-SWAP"


def prediction(*, at=T - 1, historical=False):
    signal = Forecast(BTC, T, 0.89, D(12), "a" * 64, ("12",) * 25)
    return {
        "kind": "decision",
        "source": "local",
        "sessionId": "unit",
        "decisionId": "hold",
        "result": "hold",
        **signal.evidence(at, historical=historical, fixture=False),
    }


def window(price):
    return [
        Candle(BTC, T + index * HOUR, HOUR, D(12), D(15), D(10), D(price), D(2), True)
        for index in range(24)
    ]


@pytest.mark.parametrize("price,up", [(12, False), (11, False), (13, True)])
def test_confirmed_public_outcome_only_after_maturity(pg_db, monkeypatch, price, up):
    conn, *_ = pg_db
    store = MarketStore(conn)
    event = prediction()
    assert event["predictionKind"] == "prospective"
    assert prediction(at=T)["predictionKind"] == "late"
    assert prediction(at=T + 1)["predictionKind"] == "late"
    assert prediction(at=T + 2 * DAY, historical=True)["predictionKind"] == "historical_replay"
    assert event["inputStart"] == T - 26 * HOUR and event["inputEnd"] == T - 2 * HOUR
    assert event["inputSha256"] and event["modelSha256"]
    assert event["targetEnd"] == T + DAY and event["dataSource"].startswith("okx_public")
    store.snapshot(T - 1, EVENTS, event)
    store.snapshot(T + 1, EVENTS, dict(event, sessionId="next", decisionId="again"))
    store.snapshot(
        T + 2, EVENTS, {"kind": "fill", "fillPnl": "999", "predictionId": event["predictionId"]}
    )
    instant = T + DAY - 1
    monkeypatch.setattr(labels, "now_ms", lambda: instant)
    queue = [OSError(), window(price)[:-1], window(price)]

    def read(*args):
        value = queue.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(labels, "_public_hours", read)
    assert labels.mature_labels(conn) == 0 and len(queue) == 3
    instant += 1
    assert labels.mature_labels(conn) == 0
    assert labels.mature_labels(conn) == 0
    assert not store.read(BTC, "trade", HOUR, T, T + DAY)
    assert labels.mature_labels(conn) == 1
    assert labels.mature_labels(conn) == 0
    assert len(store.read(BTC, "trade", HOUR, T, T + DAY)) == 24
    (result,) = conn.execute(
        "SELECT payload FROM snapshots WHERE category=%s", (labels.LABELS,)
    ).fetchone()
    assert result["predictionId"] == event["predictionId"]
    assert result["labelUp"] is up
    assert result["hours"] == 24 and result["availableAt"] == T + DAY
    assert len(result["publicBarsSha256"]) == 64 and not result["a13"]["eligible"]
    assert result["targetOpen"] == "12" and result["targetClose"] == str(price)
    assert "fillPnl" not in result and "probabilityUp" not in result


def test_never_backfill_fixtures_or_use_mark_prices(pg_db, monkeypatch):
    conn, *_ = pg_db
    store = MarketStore(conn)
    monkeypatch.setattr(labels, "now_ms", lambda: T + DAY)
    monkeypatch.setattr(labels, "_public_hours", lambda *_: pytest.fail("不应读外部行情"))
    store.write(window(11), "mark", T + DAY)
    store.snapshot(T, EVENTS, dict(prediction(), source="fixture"))
    assert labels.mature_labels(conn) == 0
    store.write(window(13), "trade", T + DAY)
    store.snapshot(T, EVENTS, prediction())
    assert labels.mature_labels(conn) == 1
    result = conn.execute(
        "SELECT payload FROM snapshots WHERE category=%s", (labels.LABELS,)
    ).fetchone()[0]
    assert result["labelUp"] is True
