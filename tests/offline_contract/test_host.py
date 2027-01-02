"""模拟交易所回执经实际宿主、会话和临时 PostgreSQL。"""

import json
from dataclasses import asdict
from decimal import Decimal as D

import psycopg
import pytest
import test_explore_host as fixture
from test_demo_api import response

from autosali import demo_portfolio as portfolio
from autosali.abi.pair_review import Limits
from autosali.strategies.contract import encode, sha

from .fixture_orders import Candidate
from .offline_sizing import VERSION, Budget, Capability, Consent

exchange, clock, market, venues, host = (
    fixture.exchange,
    fixture.clock,
    fixture.market,
    fixture.venues,
    fixture.host,
)


@pytest.mark.parametrize("five", [True])
@pytest.mark.parametrize(
    "host,level,side,fault",
    [
        ("levels", 1, 1, ""),
        ("levels", 3, -1, ""),
        ("levels", 1, 1, "unknown"),
        ("levels", 3, -1, "history"),
        ("levels", 1, 1, "reprice"),
        ("levels", 1, 1, "consent"),
        ((5, 5, 2000), 1, 1, "wide"),
        ((5, 5, 2000), 1, -1, "wide"),
    ],
    indirect=["host"],
)
def test_host(pg_db, host, venues, clock, five, level, side, fault):
    pytest.importorskip("numpy")
    old = venues.transport.handler
    books = {}
    for p in venues.products:
        p["ctVal"] = "0.1"
    wide = fault == "wide"
    depth = "40" if wide else "4"
    venues.partial = not wide
    if fault == "unknown":
        venues.unknown = min(p["instId"] for p in venues.products)

    def handler(req):
        path = req.url.path
        assert not path.endswith("set-leverage")
        if path.endswith("/account/leverage-info"):
            return response(
                [
                    {
                        "instId": req.url.params["instId"],
                        "mgnMode": "isolated",
                        "posSide": "net",
                        "lever": str(level),
                    }
                ]
            )
        if path.endswith("/market/books"):
            data = {
                "asks": [["100.01", depth, "0", "1"]],
                "bids": [["99.99", depth, "0", "1"]],
                "ts": str(clock[0]),
            }
            books[req.url.params["instId"]] = (
                data if fault != "reprice" else data | {"ts": str(clock[0] - 1)}
            )
            return response([data])
        if req.method == "POST" and path.endswith("/trade/order"):
            body = json.loads(req.content)
            if not body["reduceOnly"]:
                with psycopg.connect(pg_db[1], options=f"-c search_path={pg_db[2]}") as witness:
                    assert witness.execute(
                        """SELECT count(*) FROM snapshots WHERE
                      payload ? 'fixtureConsumption' AND payload->>'client'=%s""",
                        (body["clOrdId"],),
                    ).fetchone() == (1,)
        result = old(req)
        if req.method == "POST" and path.endswith("/trade/order"):
            ack = venues.orders[body["clOrdId"]]
            fill = venues.executions[ack["ordId"]]
            assert fill["fillSz"] == ack["accFillSz"]
            print(
                "回执",
                json.dumps(
                    {
                        k: fill[k]
                        for k in ("instId", "ordId", "side", "fillSz", "fillPx", "fillTime")
                    }
                    | {
                        "state": ack["state"],
                        "reduceOnly": body["reduceOnly"],
                        "requested": body["sz"],
                    }
                ),
            )
            for pos in venues.positions.values():
                pos["margin"] = str(
                    (abs(D(pos["pos"])) * 10 / D(level) + D(".25")).quantize(D(".01"))
                )
        return result

    venues.transport.handler = handler
    host.tick(0, side, review_only=True)
    t = clock[0]
    minutes = {
        p["instId"]: (t, [[t - i * 60000, "100"] for i in range(61, 0, -1)])
        for p in venues.products
    }
    run = host.run
    session = host.session
    budget = Budget(Limits(5, 500, 2000, 5000, 900000), (1, 2, 3), 4, 60)
    m, s = [
        Capability(VERSION, role, p, t, t + 1800000, budget)
        for role, p in zip(("model", "strategy"), (host.mat.digest, host.choice["bounded"]["pin"]))
    ]
    u = Consent(m.digest(), s.digest(), t, budget)
    capsule = m, s, u
    consent_pin = sha(encode(asdict(u)))
    if fault == "consent":
        consent_pin = "0" * 64
    if wide:
        for name, (_, rows) in minutes.items():
            for i, row in enumerate(rows):
                row[1] = str(100 + (i % 2) * 0.27)
            run.market.inventory_tape[1][name] = [
                (D(v), D(v), D(v), D(v), 300, 10000, 1) for _, v in rows
            ]
    run.orders = c = Candidate(
        run, session, minutes, books, capsule=capsule, consent_pin=consent_pin
    )
    db = session._journal

    def step():
        run.step(session, host.account())

    def rows():
        return [
            x[0]
            for x in db.conn.execute(
                "SELECT payload FROM snapshots WHERE payload ? 'fixtureConsumption' ORDER BY id"
            )
        ]

    if fault == "history":
        for _, v in minutes.values():
            v[0][0] += 1
    step()
    if fault in ("history", "reprice", "consent"):
        assert not venues.posts and not rows()
        return
    assert len(venues.posts) == 1, (c.screen, c.last_refusal)
    first = venues.posts[0][1]
    key = first["instId"]
    assert first["side"] == ("buy" if side > 0 else "sell")
    if wide:
        assert D(1) < D(first["sz"]) <= c.entry_limits[key][1] < 39
        host.settle()
        for _ in range(4):
            step()
            host.settle()
        total = sum(D(r["notional"]) for r in rows())
        print("单倍合成20%上限", side, total, [r["units"] for r in rows()])
        assert len(rows()) == len(venues.positions) == 5 and 400 < total <= 2000
        assert [D(r["units"]) for r in rows()] == [20, 17, 15, 14, 13]
        host.tick(1, -side, review_only=True)
        host.tick(2, -side, review_only=True)
        assert not venues.positions and not venues.protection and len(venues.posts) == 10
        assert all(body["reduceOnly"] for _, body in venues.posts[5:])
        print("单倍合成清仓", side, len(venues.posts))
        return
    assert D(1) < D(first["sz"]) <= 4 < c.entry_limits[key][1]
    assert session._state["book"][key]["pending"] and len(rows()) == 1
    step()
    assert len(venues.posts) == 1
    if fault:
        assert first["clOrdId"] in run.api._unresolved_ids
        return
    host.settle()
    venues.partial = False
    assert abs(D(session._state["book"][key]["holding"]["net"])) == 1
    for _ in range(4):
        step()
        host.settle()
    book = session._state["book"]
    assert len(book) == len(venues.protection) == len(rows()) == 5, (c.screen, c.last_refusal)
    account = host.account()
    for item in rows():
        name = item["instId"]
        pos = account.positions[name]
        leg = book[name]
        assert pos.margin == (abs(D(leg["holding"]["net"])) * 10 / D(level) + D(".25")).quantize(
            D(".01")
        )
        assert portfolio.exposure(leg, pos).margin >= pos.margin
        assert item["actual"] == str(level) and item["plan"] != item["reprice"]
        assert item["suggested"] == "1"
        print(
            "成交",
            name,
            item["side"],
            item["units"],
            leg["holding"]["net"],
            item["notional"],
            pos.margin,
            item["actual"],
            item["suggested"],
        )
    with psycopg.connect(pg_db[1], options=f"-c search_path={pg_db[2]}", autocommit=True) as other:

        def count():
            return other.execute("SELECT count(*) FROM snapshots").fetchone()[0]

        before = count()
        with pytest.raises(psycopg.errors.UniqueViolation):
            c.persist(t, session._state, {"kind": "rollback"}, rows()[0])
        assert count() == before
    assert len(host.tick(1, side)) == 5 and len(venues.posts) == 5
    host.tick(2, -side, review_only=True)
    assert not host.tick(3, -side, review_only=True)
    assert not venues.positions and not venues.protection and len(venues.posts) == 10
    assert all(body["reduceOnly"] for _, body in venues.posts[5:])
    print("清仓", side, len(venues.posts), len(rows()))
