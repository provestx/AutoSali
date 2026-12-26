from decimal import Decimal as D

import pytest

from autosali.models import Side
from autosali.risk import Breaker, add_limit, covered, level_for, risk_units
from autosali.risk.breaker import HOUR, PERIOD


def test_budget_and_add_limit():
    assert risk_units(*map(D, [10000, 220, 430, 2, 5, 1, 1])) == 14
    assert add_limit(D(60), D(40), 1, 2, D(1)) == 20
    assert not covered(Side.LONG, D(101), D(99), D(100))
    assert not covered(Side.SHORT, D(99), D(101), D(100))


def test_missing_sample_and_duplicate():
    b = Breaker()
    assert b.observe(0, level_for(3, -3)) and b.level == 2
    assert not b.observe(0, 2)
    b.observe(4 * HOUR - PERIOD, level_for(None, 0))
    b.observe(4 * HOUR, 0)
    assert b.level == 2
    b.observe(4 * HOUR + PERIOD, 0)
    assert b.level == 0


def test_no_auto_recovery():
    b = Breaker()
    assert b.observe(0, level_for(-3, -3))
    b.observe(6 * HOUR, 0)
    b.observe(6 * HOUR + PERIOD, 0)
    assert b.level == 3
    with pytest.raises(ValueError):
        b.recover(6 * HOUR + PERIOD, reconciled_flat=True, reviewed=True, confirmed=False)
    b.recover(6 * HOUR + PERIOD, reconciled_flat=True, reviewed=True, confirmed=True)
    assert b.level == 0
