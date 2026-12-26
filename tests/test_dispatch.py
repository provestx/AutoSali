from decimal import Decimal as D

import pytest

from autosali.control.drill import fixture, rehearse, reserve_case
from autosali.control.practice import DEMO_SYMBOL
from autosali.ledger.dispatch import Dispatch
from autosali.ledger.repository import Journal
from autosali.ledger.types import Status
from autosali.market import FIVE, HOUR
from autosali.models import Side
from autosali.okx.wire import Rejected
from autosali.ops import Lease
from autosali.risk.portfolio import Denied
from autosali.store import database

pytestmark = pytest.mark.postgres
SCOPE = "offline-wire"


def test_claim_survives_session_loss(pg_db):
    db, dsn, schema = pg_db
    key = reserve_case(db, SCOPE, Side.LONG, HOUR)
    with Lease(db, SCOPE) as lease:
        dispatch = Dispatch(lease)
        with db.transaction(), pytest.raises(Rejected):
            dispatch.claim(key, HOUR + 1)
        body = dispatch.claim(key, HOUR + 1)
        assert body["sz"] == "100" and body["side"] == "buy"
        with database(dsn, schema=schema) as other:
            assert Journal(other).read(SCOPE).orders[key].status == Status.UNKNOWN
            with pytest.raises(Rejected), Lease(other, SCOPE):
                pytest.fail()
    with database(dsn, schema=schema) as other, Lease(other, SCOPE) as successor:
        d = Dispatch(successor)
        assert d.claim(key, HOUR + 10) is None
        fill = fixture(body, "1", HOUR + 90, "60")
        assert d.reconcile(key, [fill, fill], actual=D(60), no_orders=True, at=HOUR + 100)
        assert not d.reconcile(key, [fill], actual=D(60), no_orders=True, at=HOUR + 101)
        assert not d.claim(key, HOUR + 110)
        saved = d.journal.read(SCOPE)
        assert len(saved.trades) == 1 and not saved.protected(saved.positions[DEMO_SYMBOL])
        assert saved.protection_action(DEMO_SYMBOL, HOUR + 2500) == "只减仓退出"
        assert saved.dispatch(HOUR + 2500, {})[0].quantity == 60


@pytest.mark.parametrize(
    "mistake",
    [
        "direction",
        "cumulative",
        "clock",
        "remaining",
        "active",
        "instrument",
        "fill",
        "unfinished",
        "quantity",
        "limit",
        "overrun",
        "missingId",
        "terminal",
    ],
)
def test_bad_evidence_keeps_unknown(pg_db, mistake):
    db, *_ = pg_db
    key = reserve_case(db, SCOPE, Side.SHORT, HOUR)
    with Lease(db, SCOPE) as lease:
        d = Dispatch(lease)
        body = d.claim(key, HOUR + 10)
        row = fixture(body, "2", HOUR + 40, "60")
        row.update(
            {
                "direction": {"side": "buy"},
                "cumulative": {"accFillSz": "61"},
                "clock": {"fillTime": str(HOUR + 200)},
                "instrument": {"instId": "BTC-USDT-SWAP"},
                "fill": {"fillSz": "75"},
                "quantity": {"sz": "200"},
                "limit": {"px": "99"},
                "overrun": {"fillPx": "99"},
                "missingId": {"tradeId": ""},
                "terminal": {},
                "unfinished": {"state": "partially_filled"},
            }.get(mistake, {})
        )
        with pytest.raises((Rejected, Denied)):
            d.reconcile(
                key,
                [dict(row, state="mmp_canceled"), row] if mistake == "terminal" else [row],
                actual=D(60 if mistake == "remaining" else -60),
                no_orders=mistake != "active",
                at=HOUR + 100,
            )
        book = d.journal.read(SCOPE)
        assert not book.positions and not book.trades
        assert book.orders[key].status == Status.UNKNOWN and not d.claim(key, HOUR + 101)


@pytest.mark.parametrize("change", ["lock", "fault", "stale", "delist", "version", "expired"])
def test_risk_change_between_reserve_and_claim(pg_db, change):
    db, *_ = pg_db
    key = reserve_case(db, SCOPE, Side.SHORT, HOUR)

    def update(book):
        if change == "lock":
            book.monitor(HOUR + FIVE, 3)
        if change == "fault":
            book.fault(HOUR + 1)
        if change == "delist":
            book.delist(DEMO_SYMBOL)
        if change == "version":
            book.publish("新版", confirmed=True)
        if change == "expired":
            book.monitor(2 * HOUR, 0)

    with Lease(db, SCOPE) as lease:
        d = Dispatch(lease)
        at = HOUR + {"stale": FIVE, "lock": FIVE, "expired": HOUR}.get(change, 1)
        d.journal.apply(SCOPE, "update", "状态变化", at, update)
        with pytest.raises((Denied, Rejected)):
            d.claim(key, at)
        assert d.journal.read(SCOPE).orders[key].status == Status.RESERVED


def test_independent_drill(pg_db):
    db, *_ = pg_db
    result = rehearse(db)
    assert [leg["direction"] for leg in result["legs"]] == ["多", "空"]
    for leg in result["legs"]:
        assert leg["requested"] == "100"
        assert leg["filled"] == leg["protected"] == leg["reduced"] == "60"
        assert leg["remaining"] == "0"
    assert db.execute("SELECT COUNT(*) FROM offline_intents").fetchone() == (4,)
