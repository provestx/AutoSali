from dataclasses import replace
from decimal import Decimal as D

import httpx
import pytest

from autosali.collector import DownloadReader, Pacer, backfill
from autosali.market import FIVE, HOUR, candle, decode_book, funding, gaps, mark, pages
from autosali.okx.wire import Endpoint, Reader, Rejected
from autosali.store import MarketStore, database

BTC = "BTC-USDT-SWAP"


def raw(index, confirmed="1"):
    return [str(HOUR * index), "100", "110", "98", "109", "1", "2", "219.74", confirmed]


def test_prices_and_time():
    x = candle(raw(1), BTC, HOUR)
    assert x.confirmed and x.quote_volume == D("219.74") and x.end_ms == 2 * HOUR
    assert not candle(raw(2, "0"), BTC, HOUR).confirmed
    assert candle(raw(1)[:5] + ["1"], BTC, HOUR, "mark").quote_volume == 0
    assert mark(
        {"instId": BTC, "instType": "SWAP", "ts": "200", "markPx": "23.01"}, BTC
    ).price == D("23.01")
    assert gaps([2, 3, 5], 1, 7, 1) == [(1, 2), (4, 5), (6, 7)]
    for rows in ([3, 2], [1, 1], [7]):
        with pytest.raises(Rejected):
            gaps(rows, 1, 7, 1)


@pytest.mark.parametrize(
    "col,value",
    [
        (0, "9"),
        (0, "0"),
        (1, "0"),
        (1, "1e3"),
        (2, "105"),
        (3, "101"),
        (4, "NaN"),
        (5, "-1"),
        (6, 3),
        (7, "-0.5"),
        (8, 1),
    ],
)
def test_bad_candle(col, value):
    row = raw(1)
    row[col] = value
    with pytest.raises(Rejected):
        candle(row, BTC, HOUR)


def test_book():
    row = {
        "ts": "200",
        "asks": [["101", "2", "0", "2"], ["102", "3", "0", "2"]],
        "bids": [["99", "3", "0", "1"]],
    }
    b = decode_book(row, BTC)
    assert b.depth(D("0.01")) == D("2.97") and b.spread == D("0.02")
    for bad in (
        dict(row, asks=row["asks"][::-1]),
        dict(row, bids=[]),
        dict(row, bids=row["asks"][:1]),
    ):
        with pytest.raises(Rejected):
            decode_book(bad, BTC)


def fake(rows):
    return httpx.Response(200, json={"code": "0", "data": rows})


def test_confirmed_only_and_pagination():
    calls = []

    def response(req):
        calls.append(int(req.url.params["after"]))
        return fake(([raw(5, "0"), raw(4), raw(3), raw(3)], [raw(2), raw(1)])[len(calls) - 1])

    with httpx.Client(transport=httpx.MockTransport(response)) as c:
        items = list(pages(Reader(c), BTC, "1H", 2 * HOUR, 6 * HOUR))
    assert calls == [6 * HOUR, 3 * HOUR]
    assert [[x.start_ms // HOUR for x in part] for part in items] == [[3, 4], [2]]


def test_stalled_page():
    with (
        httpx.Client(transport=httpx.MockTransport(lambda _: fake([raw(5)]))) as c,
        pytest.raises(Rejected),
    ):
        list(pages(Reader(c), BTC, "1H", HOUR, 5 * HOUR))


def test_funding_uses_actual_rate_and_nonfixed_spacing():
    rows = [
        {
            "instId": BTC,
            "instType": "SWAP",
            "fundingTime": str(t),
            "realizedRate": "-0.001",
            "fundingRate": "1",
        }
        for t in (9, 5, 3, 1)
    ]
    with httpx.Client(transport=httpx.MockTransport(lambda _: fake(rows))) as c:
        assert funding(Reader(c), BTC, 3, 10) == dict.fromkeys([3, 5, 9], D("-0.001"))


def test_retries_public_only(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    responses = iter([httpx.Response(503), httpx.Response(429), fake([])])
    with httpx.Client(transport=httpx.MockTransport(lambda _: next(responses))) as c:
        reader = DownloadReader(c, Pacer())
        with pytest.raises(Rejected):
            reader.get(Endpoint.CONFIG)
        assert reader.get(Endpoint.CANDLES) == []


@pytest.mark.postgres
def test_pg_idempotent_conflict_and_reopen(pg_db):
    conn, dsn, schema = pg_db
    store = MarketStore(conn)
    a, b, c = [candle(raw(i), BTC, HOUR) for i in (1, 2, 3)]
    assert store.write([a, a, c], "trade", 4 * HOUR) == 2
    assert store.write([a], "trade", 4 * HOUR) == 0
    for batch in ([replace(a, confirmed=False)], [b, replace(c, close=D(100))]):
        with pytest.raises(Rejected):
            store.write(batch, "trade", 4 * HOUR)
    with pytest.raises(Rejected):
        store.write([c], "trade", 4 * HOUR - 1)
    assert store.write([b], "mark", 4 * HOUR) == 1
    with database(dsn, schema=schema) as other:
        reload = MarketStore(other)
        assert reload.read(BTC, "trade", HOUR, HOUR, 4 * HOUR) == [a, c]
        assert reload.missing(BTC, "trade", HOUR, HOUR, 4 * HOUR) == [(2 * HOUR, 3 * HOUR)]
        assert reload.missing(BTC, "trade", FIVE, HOUR, 4 * HOUR) == [(HOUR, 4 * HOUR)]
        reload.write_funding(BTC, {HOUR: D("0.01")})
        with pytest.raises(Rejected):
            reload.write_funding(BTC, {HOUR: D("0.02")})


@pytest.mark.postgres
def test_pg_resume_holes(pg_db):
    store = MarketStore(pg_db[0])
    calls = []

    def send(req):
        calls.append(int(req.url.params["after"]))
        if len(calls) == 1:
            return fake([raw(3), raw(1)])
        return fake([raw(2)])

    with httpx.Client(transport=httpx.MockTransport(send)) as c:
        reader = Reader(c)
        results = [backfill(reader, store, BTC, "1H", HOUR, 4 * HOUR) for _ in range(3)]
    assert calls == [4 * HOUR, 3 * HOUR]
    assert [(r.inserted, r.missing) for r in results] == [(2, 1), (1, 0), (0, 0)]
    assert pg_db[0].execute("SELECT count(*) FROM market_audit").fetchone()[0] == 3
