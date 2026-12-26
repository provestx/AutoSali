from dataclasses import replace
from decimal import Decimal as D

import pytest

from autosali.models import Instrument, Side
from autosali.risk.portfolio import Denied, Exposure, StudyLimits, Terms, allocate, ioc_price

BTC = Instrument("BTC-USDT-SWAP", D(1), D(1), D(1), D(".1"), D(125), 1)
TERMS = Terms(D(10000), D(10000), D(100), D(0), D(0), D(1), {1: D(0), 2: D(50)})
LIMITS = StudyLimits("B", D(".1"), D(".01"), 2, 2000)


def plan(terms=TERMS, other=None, pending=D(0), side=Side.LONG):
    return allocate(
        BTC,
        side,
        D(100),
        D(100 - 2 * side),
        D(100 - 5 * side),
        terms,
        LIMITS,
        other or Exposure(),
        Exposure(),
        pending,
        D(100),
    )


def test_independent_budgets_and_notional_limits():
    p = plan(other=Exposure(D(220), D(430)))
    assert p.quantity == 14 and p.exposure == Exposure(D(28), D(70), D(1400), D(1400))
    assert plan(other=Exposure(notional=D(13950))).quantity == 10
    with pytest.raises(Denied):
        plan(other=Exposure(D(249), D(499)))
    with pytest.raises(Denied):
        plan(other=Exposure(notional=D("15000.01")))
    assert plan(replace(TERMS, fee_rate=D(".001"), slippage=D(".1"))).quantity < 20


def test_leverage_never_extends_risk_margin_and_priority():
    assert plan().quantity == 20 and plan().leverage == 1
    assert plan(pending=D(7900)).leverage == 2
    assert plan(pending=D(8500)).quantity == 10
    with pytest.raises(Denied):
        plan(pending=D(9000))
    assert plan(replace(TERMS, liquidation={2: D(94), 3: D("94.9")})).leverage == 2
    with pytest.raises(Denied):
        plan(replace(TERMS, dynamic_buffer=D(2), liquidation={2: D(94)}))
    with pytest.raises(Denied):
        plan(replace(TERMS, liquidation={100: D(0)}))
    assert plan(replace(TERMS, liquidation={100: D(0)}, high_confidence=True)).quantity == 20
    with pytest.raises(Denied):
        plan(replace(TERMS, liquidation={101: D(0)}, high_confidence=True))


def test_short_and_limits():
    assert plan(replace(TERMS, liquidation={1: D(210)}), side=Side.SHORT).quantity == 20
    with pytest.raises(Denied):
        plan(replace(TERMS, liquidation={2: D("105.99")}), side=Side.SHORT)
    with pytest.raises(Denied):
        replace(LIMITS, reserve_rate=D(0))
    with pytest.raises(ValueError):
        replace(TERMS, equity=D("NaN"))
    args = (D(100), D(2), D(".12"), D(".003"), D(".1"))
    assert ioc_price(Side.LONG, *args) == D("100.2")
    assert ioc_price(Side.SHORT, *args) == D("99.8")
    assert ioc_price(Side.LONG, *args, reduce_only=True) == D("99.8")
    assert ioc_price(Side.LONG, D(100), D(50), D(1), D(".002"), D(".1")) == D("100.2")
