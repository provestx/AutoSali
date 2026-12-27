"""本机兼容检查拒绝旧回放、错位时钟、缺证和把模拟结果当 A13 真值。"""

import hashlib
import json
from decimal import Decimal

import pytest

from autosali import demo_session_a13 as a13
from autosali import demo_session_labels as labels
from autosali.demo_session_journal import EVENTS
from autosali.demo_session_signal import Forecast
from autosali.market import DAY, HOUR
from autosali.models import Candle
from autosali.store import MarketStore

T = 20_000 * DAY
BTC = "BTC-USDT-SWAP"


def record():
    forecast = Forecast(BTC, T, 0.51, Decimal(5), "a" * 64, ("5",) * 25)
    return {
        **forecast.evidence(T - 2000, historical=False, fixture=False),
        "kind": "decision",
        "source": "local",
        "result": "hold",
        "modelDigest": "b" * 64,
    }


def test_a13_does_not_claim_native_venue_or_witness():
    row = record()
    assert row["inputEnd"] == T - 2 * HOUR and row["inputEndExclusive"] == T - HOUR
    assert a13.timing(row, T - 1) == "prospective"
    before = dict(row)
    result = a13.check(row, T - 1)
    assert result["loggedUtc"].endswith("23:59:59.999000Z")
    assert result["inputStartUtc"].endswith("22:00:00Z")
    assert result["inputEndUtc"].endswith("23:00:00Z")
    assert not result["eligible"] and not result["independent"]
    assert {"venue", "independent_witness", "dual_models_and_references"} <= set(
        result["missingOrIncompatible"]
    )
    assert "input_evidence" not in result["missingOrIncompatible"]
    assert row == before and "prediction_sha256" not in result
    assert a13.digest({"z": 1, "a": "中"}) == hashlib.sha256(b'{"a":"\\u4e2d","z":1}').hexdigest()


def test_no_reclassification_or_rounding_to_fit_a13():
    row = record()
    assert a13.timing(row, T) == "late"
    assert a13.timing(row, T - 3000) is None
    assert a13.timing(dict(row, dataSource=None), T - 1) is None
    assert a13.timing(dict(row, inputEnd=T - HOUR), T - 1) is None
    assert a13.timing(dict(row, model="ProvMO 0.1"), T - 1) == "historical_replay"
    assert a13.timing(row, None) is None
    assert a13.timing(dict(row, dataSource="provmo_holdout24"), T - 1) == "historical_replay"
    del row["inputEndExclusive"]
    assert a13.timing(row, T - 1) is None
    row.update(inputSha256=None, modelDigest=None, probabilityUp="0.1234567890123")
    flags = a13.check(row, T - 1)["missingOrIncompatible"]
    assert {"before_target", "input_window", "input_evidence", "modelDigest", "p"} <= set(flags)
    assert row["probabilityUp"] == "0.1234567890123"


@pytest.mark.parametrize("kind", ["fill", "order", "direction_24h", "account"])
def test_a13_review_is_not_an_export_or_approval(kind):
    marker = "sensitive-placeholder"
    result = a13.check(
        {"kind": kind, "source": "fixture", "reason": marker, "uid": marker, "ordId": marker}, None
    )
    assert not result["eligible"] and "fixture" in result["missingOrIncompatible"]
    assert marker not in json.dumps(result) and result["loggedUtc"] is None


@pytest.mark.postgres
def test_label_waits_for_all_receipts_and_preserves_old_record(pg_db, monkeypatch):
    conn, *_ = pg_db
    store = MarketStore(conn)
    before = record()
    del before["inputEndExclusive"]
    store.snapshot(T - 1, EVENTS, before)
    hours = [
        Candle(
            BTC,
            T + i * HOUR,
            HOUR,
            Decimal(5),
            Decimal(6),
            Decimal(4),
            Decimal(5),
            Decimal(8),
            True,
        )
        for i in range(24)
    ]
    store.write(hours, "trade", T + DAY + 1000)
    monkeypatch.setattr(labels, "now_ms", lambda: T + DAY)
    assert labels.mature_labels(conn) == 0
    monkeypatch.setattr(labels, "now_ms", lambda: T + DAY + 1000)
    assert labels.mature_labels(conn) == 1
    stored = conn.execute("SELECT payload FROM snapshots WHERE category=%s", (EVENTS,)).fetchone()
    assert stored[0] == before
    label = conn.execute(
        "SELECT payload FROM snapshots WHERE category=%s", (labels.LABELS,)
    ).fetchone()[0]
    assert label["predictionKind"] is None and label["labelUp"] is False
    assert label["availableAt"] == T + DAY + 1000 and label["hours"] == 24
    assert (
        not label["a13"]["eligible"]
        and "independent_truth_clocks" in label["a13"]["missingOrIncompatible"]
    )
