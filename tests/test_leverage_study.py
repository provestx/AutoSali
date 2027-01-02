from dataclasses import replace
from decimal import Decimal as D
from types import SimpleNamespace as NS

import pytest

from autosali.abi.explore import Window
from autosali.abi.leverage_study import Scenario, advise

T = 1798881300000
W = Window(
    NS(fixed=True, rule=NS(targetBps=80)),
    "a" * 64,
    "b" * 64,
    T,
    5,
    400,
    60,
    0,
    "c" * 64,
    NS(perSymbolBps=80),
    T + 9000000,
    levels=(1, 2, 3),
)
X = Scenario(
    T,
    1,
    3,
    3,
    D(80),
    D(400),
    D(100),
    D(90),
    D(60),
    D(25),
    D(2),
    D(5),
    {1: D(9000), 2: D(4000), 3: D(2500)},
)


@pytest.mark.parametrize("budget,level", [(90, 1), (42, 2), (29, 3), (20, None)])
def test_advice_only(budget, level):
    result = advise(W, replace(X, margin_budget_bps=D(budget)))
    assert result.suggested == level and result.notional_bps == 80
    assert result.differs == (level in (1, 2))
    assert result.actual == 3


@pytest.mark.parametrize(
    "change",
    [
        {"user_max": 2, "margin_budget_bps": D(29)},
        {"volatility_bps": D(400)},
        {"risk_budget_bps": D(1)},
        {"buffers": {3: D(20)}},
        {"depth_bps": D(79)},
        {"remaining_bps": D(79)},
        {"notional_bps": D(81)},
        {"actual": True},
        {"target": T + 1},
        {"target": W.until - 900000},
        {"cost_bps": D(63)},
        {"direction": -1},
        {"buffers": {True: D(5000)}},
        {"volatility_bps": D("NaN")},
    ],
)
def test_no_advice_when_blocked(change):
    assert advise(W, replace(X, **change)).suggested is None


def test_grid_and_legacy():
    assert advise(replace(W, levels=(1,)), replace(X, margin_budget_bps=D(29))).suggested is None
    next_grid = replace(X, target=T + 900000, mean_bps=D(-2), direction=-1, margin_budget_bps=D(42))
    assert advise(W, next_grid).suggested == 2
    assert advise(W, X).suggested == 1
