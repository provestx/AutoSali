from dataclasses import replace

import pytest
from test_strategy_library import RULES

from autosali.settings import Rejected
from autosali.strategies.contract import Rule, catalog
from autosali.strategies.portfolio import INDEX_V2, PRESETS, Selection, check_v2


def test_separate_strategy_versions():
    index = {"schema": INDEX_V2, "revision": 2, "entries": [r.entry() for r in (*RULES, *PRESETS)]}
    assert len(check_v2(index)) == 6
    with pytest.raises(Rejected):
        catalog(index)
    for old, new in zip(RULES, PRESETS, strict=True):
        assert old.id == new.id and old.digest != new.digest
        assert old.longPercent == new.longPercent and old.floorBps == new.floorBps
        assert Rule.checked(old.entry()).maxPositions == 1
        with pytest.raises(Rejected):
            Selection(old, 3)
        with pytest.raises(Rejected):
            Rule.checked(new.entry())
        for limit in (1, 2, 3):
            assert Selection(new, limit).positions == limit
        for limit in (0, False, True, 4, "2", 2.0):
            with pytest.raises(Rejected):
                Selection(new, limit)
    for bad in (
        replace(new, floorBps=False),
        replace(new, maxPositions=4),
        replace(new, shortPercent=46),
        replace(new, minApp="0.5.11"),
    ):
        with pytest.raises(Rejected):
            check_v2({**index, "entries": [*index["entries"][:-1], bad.entry()]})
