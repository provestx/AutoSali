from decimal import Decimal as D

import pytest

from autosali.models import Side
from autosali.okx.depth import Depth
from autosali.okx.wire import Rejected


def test_walk_and_remove():
    s = "PNUT-USDT-SWAP"
    book = Depth(s)
    row = {
        "instId": s,
        "ts": "1",
        "asks": [["100", "60", "1"], ["102", "80", "1"]],
        "bids": [["98", "5", "1"]],
    }
    with pytest.raises(Rejected):
        book.update({**row, "action": "update"})
    book.update({**row, "action": "snapshot"})
    assert book.walk(Side.LONG, D(100), D(101)).quantity == 60
    assert book.walk(Side.LONG, D(100), None).average == D("100.8")
    assert book.walk(Side.SHORT, D(6), D(99)).quantity == 0
    book.update(
        dict(row, action="update", asks=[["100", "0", "0"]], bids=[["98", "10", "2"]], ts="2")
    )
    assert book.best() == (98, 102)
    with pytest.raises(Rejected):
        book.update(dict(row, action="update", ts="1"))
