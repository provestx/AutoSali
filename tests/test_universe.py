from dataclasses import replace
from decimal import Decimal as D

import pytest

from autosali.market import HOUR
from autosali.models import Candle
from autosali.okx.wire import Rejected
from autosali.survey import notice_review
from autosali.universe import Liquidity, Pool, liquidity_order, turnover7

BTC = "BTC-USDT-SWAP"


def liquidity(i):
    return Liquidity(f"X{i}-USDT-SWAP", 100, D(i + 1), D("0.1"), D(i + 2), D(1))


def test_median_complete_only():
    rows = [
        Candle(BTC, (i + 1) * HOUR, HOUR, D(2), D(3), D(1), D(2), D(i // 24), True)
        for i in range(168)
    ]
    assert turnover7(rows, 169 * HOUR) == 72
    rows[-1] = replace(rows[-1], confirmed=False)
    with pytest.raises(Rejected):
        turnover7(rows, 169 * HOUR)


def test_explicit_time_stable_order_and_waitlist():
    sample = [liquidity(i) for i in range(30)]
    old = Pool(0, ()).refresh(101, sample, confirmations=2)
    assert len(old.members) == 30 and old.members[0] == "X29-USDT-SWAP"
    first = old.refresh(102, [*sample, liquidity(30)], confirmations=2)
    assert first.members == old.members and len(first.waiting) == 1
    second = first.refresh(103, [*sample, liquidity(30)], confirmations=2)
    assert second.members[0] == "X30-USDT-SWAP" and old.members[-1] not in second.members
    assert len(second.disable({second.members[0]}).members) == 29
    assert liquidity_order(sample, 101) == liquidity_order(sample[::-1], 101)
    with pytest.raises(Rejected):
        liquidity_order(sample, 99)
    with pytest.raises(Rejected):
        old.refresh(101, sample, confirmations=2)
    assert not Pool(0, ()).refresh(100, [], confirmations=1).members


def test_notices_are_hints():
    titles = [
        "OKX to delist perpetual futures for BTCUSDT",
        "SOL spot trading pair",
        "OKX to delist several perpetual futures",
        "ZIL crypto migration",
    ]
    blocked, unknown = notice_review(
        [{"标题": t, "链接": str(i)} for i, t in enumerate(titles)],
        [BTC, "SOL-USDT-SWAP", "ZIL-USDT-SWAP"],
    )
    assert blocked == {BTC, "ZIL-USDT-SWAP"} and unknown == ["0", "1", "2", "3"]


def test_confirmed_batch_title_change_and_short_symbol():
    from autosali.okx.reviews import lookup, quarantined, reviewed

    url = "https://www.okx.com/help/okx-to-delist-several-perpetual-futures-20260224"
    review = reviewed()[url]
    pub = review["公布毫秒"]
    row = {"链接": url, "公布时间": pub, "标题": "OKX to delist several perpetual futures"}
    assert lookup(row) == review
    assert lookup({**row, "标题": row["标题"] + " updated"}) is None
    assert "CAT-USDT-SWAP" in quarantined(pub) and "CAT-USDT-SWAP" not in quarantined(pub - 1)
    assert "KITE-USDT-SWAP" in quarantined(1798293600000)
    block, unknown = notice_review(
        [row, {"链接": "unreviewed", "标题": "Announcement on token migration"}],
        ["CAT-USDT-SWAP", "A-USDT-SWAP"],
    )
    assert block == {"CAT-USDT-SWAP"} and unknown == ["unreviewed"]


def test_notice_pagination_incomplete_or_changed():
    from unittest.mock import Mock

    from autosali.survey import notices

    reader = Mock()
    item = {
        "pTime": "10",
        "title": "Announcement",
        "annType": "announcements-delistings",
        "url": "https://www.okx.com/help/event",
    }
    reader.get.return_value = [{"totalPage": "2", "details": [item]}]
    with pytest.raises(Rejected, match="重叠"):
        notices(reader, 20)
    with pytest.raises(Rejected, match="页数"):
        notices(reader, 20, pages=1)
    with pytest.raises(Rejected, match="更新"):
        notices(reader, 5)
