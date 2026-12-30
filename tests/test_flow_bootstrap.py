"""只核对模拟基准计分，合成记录不通向实时模型或订单。"""

from dataclasses import replace

import pytest
from test_local_risk import NOW, PIN, T, _check, _records, _source

from autosali.abi.local_risk import MINUTE
from autosali.flow_market_feed import HOUR, calendar
from autosali.settings import Rejected


def test_bootstrap_separate_evidence():
    roster, rows = _records(T)
    for row in rows[:-1]:
        row["history"] = {
            "schema": "autosali.public-replay.v1",
            "inputSha256": PIN,
            "cutoffMs": row["targetMs"] - MINUTE,
            "computedUpperMs": NOW - 10,
        }
    slots = tuple(row["targetMs"] for row in rows[:-1])

    def merged():
        source = _source(roster, rows)
        return replace(source, anchors=lambda *k: replace(source.anchors(*k), history_slots=slots))

    with pytest.raises(Rejected):
        _check(_source(roster, rows))
    assert _check(merged()).anchors.history_slots == slots
    rows[2]["history"]["computedUpperMs"] = NOW + 1
    with pytest.raises(Rejected):
        _check(merged())
    rows[2]["history"]["computedUpperMs"] = NOW - 10
    rows[2]["history"]["cutoffMs"] += MINUTE
    with pytest.raises(Rejected):
        _check(merged())


def test_variable_calendar_cannot_erase_an_announced_payment():
    dates = tuple(T - h * HOUR for h in (24, 20, 16, 14, 13, 12, 8, 4))
    edges = {dates[2]: [dates[3], T - 26 * HOUR, 0]}
    assert calendar(T, T - 40 * HOUR, dates, edges) == dates
    with pytest.raises(Rejected):
        calendar(T, T - 40 * HOUR, dates[:3] + dates[4:], edges)
