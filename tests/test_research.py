from dataclasses import replace
from decimal import Decimal as D

import pytest

from autosali.models import Side
from autosali.research.execution import Config, match
from autosali.research.limits import GROUPS, Holding, limits


def test_nominal_and_severity():
    x = Holding("A", D(50), D(100), D(1), D(10), D(".3"))
    assert len(GROUPS) == 9
    for k in ("B1", "B2", "B3"):
        r = limits(k, D(9000), [x], D(".10"))
        assert D(".111") < r.ratio < D(".112")
        assert r.targets == ({"A": 45} if k != "B3" else {})
    assert limits("B2", D(9000), [x], D(".15")).targets == {}
    holdings = [
        replace(x, symbol=s, quantity=D(24), strength=D(30 if s != "E" else 20)) for s in "ABCDE"
    ]
    assert limits("A1", D(10000), holdings, D(".1")).targets == {"E": D(4)}
    holdings[-1] = replace(holdings[-1], quantity=D(30))
    assert limits("A1", D(10000), holdings, D(".1")).targets == {"E": D(4)}


def test_entry_impact_liquidity_and_limit():
    args = D(100), Side.LONG, D(100), D(6000), D(".01"), D(1)
    assert match(*args, D("100.02"), Config("A1")) == (0, 0)
    assert match(*args, D("100.03"), Config("A1")) == (60, D("100.03"))
    assert match(*args, None, Config("C2")) == (60, D("100.10"))


def test_immutable_tape_and_no_automatic_recovery():
    np = pytest.importorskip("numpy")
    pytest.importorskip("polars")
    from autosali.market import DAY, FIVE, HOUR
    from autosali.models import Candle, Instrument
    from autosali.research.dataset import PRICE_SCALE, VOL_SCALE, Tape
    from autosali.research.run import Trial
    from autosali.strategy import Score

    start = 32 * DAY
    end = start + HOUR
    t = Tape(DAY, end, end)
    symbol = "BTC-USDT-SWAP"
    t.instruments[symbol] = Instrument(symbol, D(1), D(1), D(1), D(".01"), D(2), 1)
    t.members[start] = (symbol,)
    t.scores[start] = {symbol: Score(symbol, start, D(90), D(10), D(100), D(99), D(90), D(1), D(2))}
    t.hourly[symbol] = {}
    for i in range(74):
        at = start - i * HOUR
        t.hourly[symbol][at] = Candle(
            symbol, at - HOUR, HOUR, D(100), D(100), D(100), D(100), D(10000), True
        )
    t.minute[symbol] = np.tile(
        np.array([100 * PRICE_SCALE] * 4 + [100000 * VOL_SCALE]), ((end - DAY) // 60000, 1)
    )
    for at in range(start, end, FIVE):
        t.levels[at] = 3 if at == start + FIVE else 0
    results = []
    for group in GROUPS:
        r = Trial(t, Config(group)).run(start, end)
        assert r.summary["期末余仓"] == 0 and r.summary["三级锁定"]
        assert len(r.orders) == 2 and r.orders[1]["只减仓"]
        assert r.orders[0]["时间"] == start + 60000
        assert r.summary["正常预算峰值"] <= D(".005") and r.summary["兜底预算峰值"] <= D(".01")
        assert r.summary["净收益率"] < 0
        results.append(r)
    assert Trial(t, Config("A1")).run(start, end) == results[0]


def test_confirmed_delisting_visible_only_after_publication():
    from autosali.okx.notices import DELISTINGS, banned_at

    for n in DELISTINGS:
        assert n.symbol not in banned_at(n.published - 1)
        assert n.symbol in banned_at(n.published)
        assert n.symbol in banned_at(n.deadline + 1)
