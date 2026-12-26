from dataclasses import replace
from decimal import Decimal as D

import pytest

from autosali.market import FIVE, HOUR
from autosali.models import Candle, Side
from autosali.okx.wire import Rejected
from autosali.risk.monitor import BTC, HISTORY, Monitor, decision
from autosali.strategy import (
    Candidate,
    Distribution,
    Hourly,
    Score,
    correlation,
    next_candidate,
    target,
)


def bar(i, close, interval=HOUR):
    x = D(close)
    return Candle(BTC, i * interval, interval, x, x + 1, x - 1, x, D(100 + i % 11), True)


def test_causal_hourly():
    model = Hourly(BTC)
    for i in range(1, 229):
        assert model.update(bar(i, 100 + i % 4), D(0)) is None
    result = model.update(bar(229, 126), D(0))
    assert result.upper == 104 and result.lower == 99 and result.close == 126
    assert result.signal(70) == Side.LONG and 0 <= result.short <= 100
    assert model.update(bar(229, 126), D(0)) is None
    with pytest.raises(Rejected):
        model.update(bar(229, 127), D(0))
    with pytest.raises(Rejected):
        model.update(replace(bar(230, 125), confirmed=False), D(0))
    assert model.update(bar(231, 102), D(0)) is None and len(model.rows) == 1


def test_strict_breakouts_and_target():
    s = Score(BTC, HOUR, D(99), D(99), D(101), D(101), D(98), D(5), D(2))
    assert s.signal(80) is None
    assert replace(s, close=D(98)).signal(70) is None
    assert replace(s, close=D("97.99")).signal(80) == Side.SHORT
    assert replace(s, close=D("101.01"), long=D("74.99")).signal(75) is None
    weak = replace(s, trend=D(1))
    for strong, n in ((2, 1), (3, 3), (6, 5)):
        assert target([s] * strong + [weak] * (10 - strong), set("123456")) == n
    assert target([s], set()) == 0


def test_competition_recalculates_penalty():
    x = tuple(D(i) for i in range(72))
    assert correlation(x, x, 72) == 1
    with pytest.raises(Rejected):
        correlation(x, (D(1),) * 72, 72)
    front = Candidate("A", Side.LONG, D(92), D(".01"))
    second = Candidate("B", Side.LONG, D(90), D(".01"))
    hedge = Candidate("C", Side.SHORT, D(80), D(".01"))
    candidates = [front, second, hedge]
    vectors = {name: x for name in "ABC"}
    assert next_candidate(candidates, {}, vectors, length=72, penalty=20) == front
    assert (
        next_candidate([second, hedge], {"A": Side.LONG}, vectors, length=72, penalty=20) == hedge
    )


def test_five_minutes_need_previous_30_days_and_no_gap():
    m = Monitor(BTC)
    for i in range(HISTORY + 1):
        assert m.update(bar(i, 100, FIVE)) is None
    assert m.update(bar(HISTORY + 1, 101, FIVE)) == 3
    assert m.update(bar(HISTORY + 3, 99, FIVE)) is None
    assert not m.moves.ready()
    w = Distribution(2)
    w.append(D(0))
    w.append(D(8))
    assert w.rank(D(0)) == 25
    w.append(D(5))
    assert w.rank(D(0)) == 0 and w.quantile(950) == 8


def test_monitor_exclude_btc_missing_and_opposite():
    ms = tuple([BTC] + [f"A{i}" for i in range(29)])
    observed = dict.fromkeys(ms, 0)
    observed[BTC] = 3
    for i in range(14):
        observed[f"A{i}"] = 3
    assert decision(ms, observed) == 2
    observed["A14"] = 3
    assert decision(ms, observed) == 3
    observed[BTC] = -3
    assert decision(ms, observed) == 2
    observed["A15"] = None
    assert decision(ms, observed) is None
    assert decision(ms[:29], observed) is None
