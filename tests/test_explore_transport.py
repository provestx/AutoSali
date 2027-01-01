"""演练只用 MockTransport。所有账户、信号、时钟和成交均为测试数据。"""

import json
from decimal import Decimal as D

import httpx
import pytest
import test_demo_portfolio as venue
from test_demo_api import response
from test_demo_modules import STEP, fixture, t
from test_explore import sample

from autosali.explore_fixture import FixtureRun
from autosali.flow_directional import journal
from autosali.strategies.contract import encode, sha
from autosali.updates.payload import decode

PROFILE = {
    "sameMeanKeepsPosition": True,
    "oppositeConfirmations": 2,
    "weakSignalMayAdd": False,
    "reverseNetBps": 0,
    "replacementNetBps": 0,
    "perSymbolBps": 2490,
}

exchange, clock, market, venues = venue.exchange, venue.clock, venue.market, venue.venues


@pytest.fixture
def desk(venues, clock, tmp_path, request):
    clock[0] = t
    args, _, _ = sample()
    if getattr(request, "param", None):
        raw = encode(decode(args["strategy"][0]) | {"review": request.param})
        args["strategy"] = raw, sha(raw)
        args["confirmation"]["strategyPin"] = sha(raw)
    names = tuple(sorted(r["instId"] for r in venues.products))
    for row in venues.products:
        row.update(ctVal="1", minSz="1")
    previous = venues.transport.handler

    def send(req):
        if (
            req.url.path.endswith("/public/instruments")
            and "x-simulated-trading" not in req.headers
        ):
            assert req.method == "GET" and "ok-access-key" not in req.headers
            return response(venues.products)
        return previous(req)

    venues.transport = httpx.MockTransport(send)
    with venues.api() as api:
        run = FixtureRun(
            api, args, tmp_path / "run.sqlite", wait=lambda ms: clock.__setitem__(0, clock[0] + ms)
        )
        run.start()

        def review(i, side=1, edge=5):
            clock[0] = t + i * STEP
            f = fixture(side, edge, t=clock[0], names=names, prior=journal(run.book))[3]
            return run.review(f, clock[0] - 1000, dict.fromkeys(names, D(1)))

        try:
            yield run, review, names
        finally:
            run.close()


def test_roundtrip(desk, venues):
    run, review, names = desk
    assert review(0) == "open", run.gaps
    assert set(run.book) == set(names)
    assert len(venues.posts) == len(names) == len(venues.protection)
    assert review(1) == "hold"
    assert len(venues.posts) == len(names)
    assert review(2, -1) == "exit"
    assert not run.book and not venues.positions and not venues.protection
    assert len(venues.posts) == len(names) * 2
    assert all(r["reduceOnly"] for _, r in venues.posts[len(names) :])
    assert len({r["clOrdId"] for _, r in venues.posts}) == len(venues.posts)
    assert not run.pending()
    assert all(
        any(e["kind"] == "fill" for e in json.loads(row[0]))
        for row in run.db.execute("SELECT events FROM requests")
    )


def test_drop_ack(desk, venues, clock):
    run, review, names = desk
    post = venues.post
    old = venues.data["trade/order"]
    probes = []

    def delayed(req):
        if req.url.params.get("instId") == names[0]:
            probes.append((clock[0], req.url.params["clOrdId"]))
            if clock[0] < t + 100:
                raise httpx.ReadTimeout("fixture")
        return old(req)

    def lost(req):
        result = post(req)
        if json.loads(req.content)["instId"] == names[0]:
            raise httpx.ReadTimeout("fixture")
        return result

    venues.post = lost
    venues.data["trade/order"] = delayed
    assert review(0) == "open"
    assert probes[-1][0] == t + 100 and len({cid for at, cid in probes}) == 1
    assert len(venues.posts) == len(names) and not run.api._unknown and not run.pending()
    assert review(1) == "hold"
    assert len(venues.posts) == len(names)


def test_quote_down(desk, venues, clock):
    run, review, names = desk
    old = venues.transport.handler
    attempts = []

    def offline(req):
        if req.url.path.endswith("/market/books") and req.url.params.get("instId") == names[0]:
            attempts.append(clock[0])
            raise httpx.ReadTimeout("fixture")
        return old(req)

    venues.transport.handler = offline
    assert review(0) == "open"
    assert attempts == [t, t + 100, t + 350]
    assert set(run.book) == set(names[1:])
    venues.transport.handler = old
    assert review(1) == "open"
    assert set(run.book) == set(names)
    assert len(venues.posts) == len(names)


def test_partial(desk, venues):
    run, review, names = desk
    venues.partial = True
    assert review(0) == "open"
    assert all(v["holding"]["net"] == "1" for v in run.book.values())
    assert review(1) == "hold"
    assert len(venues.posts) == len(names)
    assert review(2, -1) == "exit"
    assert all(post["sz"] == "1" for _, post in venues.posts[len(names) :])


def test_pending_restart(desk, venues, clock, tmp_path):
    run, review, names = desk
    old = venues.post

    def lost(req):
        old(req)
        venues.hide.add(names[0])
        raise httpx.ReadTimeout("fixture")

    venues.post = lost
    assert review(0) == "pending"
    assert len(venues.posts) == 1 and run.pending()
    run.api.pause()
    venues.hide.clear()
    with venues.api() as api:
        fresh = FixtureRun(api, run.auth, tmp_path / "run.sqlite", wait=run.wait)
        try:
            fresh.start()
            assert fresh.recover()
            assert not fresh.pending() and set(fresh.book) == {names[0]}
            assert fresh.recover()
            assert len(venues.posts) == 1
        finally:
            fresh.close()


def test_revocation(desk, venues):
    run, review, names = desk
    assert review(0) == "open"
    run.auth["revoked"].append(run.auth["strategy"][1])
    with pytest.raises(ValueError):
        review(1)
    assert not venues.positions and not run.book
    assert all(p["reduceOnly"] for _, p in venues.posts[len(names) :])


def test_protection_priority(desk, venues):
    run, review, names = desk
    assert review(0) == "open"
    venues.protection.pop(names[0])
    assert run.protect()
    assert venues.posts[-1][1]["reduceOnly"] and venues.posts[-1][1]["instId"] == names[0]
    assert not run.protect()
    assert len(venues.posts) == len(names) + 1


@pytest.mark.parametrize("lever", [1, 2, 3, 5])
def test_margin(desk, venues, lever):
    run, review, names = desk
    old = venues.post

    def post(req):
        result = old(req)
        for pos in venues.positions.values():
            pos["margin"] = str(abs(D(pos["pos"])) * D(pos["markPx"]) / lever)
        return result

    venues.post = post
    venues.data["account/leverage-info"] = lambda req: response(
        [
            {
                "instId": req.url.params["instId"],
                "mgnMode": "isolated",
                "posSide": "net",
                "lever": str(lever),
            }
        ]
    )
    assert review(0) == "open"
    audit = json.loads(run.db.execute("SELECT evidence FROM reviews").fetchone()[0])
    assert all(pos["leverage"] == lever for pos in audit["positions"].values())
    assert D(audit["margin"]) == sum(D(pos["margin"]) for pos in venues.positions.values())
    assert D(audit["ratio"]) == D(audit["margin"]) / D(audit["equity"])
    assert D(audit["fees"]) == D(".001") * len(names)
    assert D(audit["riskNormal"]) < D(audit["riskBackup"]) < D(audit["margin"])
    assert D(audit["gross"]) >= D(audit["margin"])


@pytest.mark.parametrize("desk", [PROFILE], indirect=True)
def test_streak_restart(desk, venues, clock, tmp_path):
    run, review, names = desk
    assert review(0) == "open"
    assert review(1, -1) == "hold"
    assert all(leg["oppositeStreak"] == 1 for leg in run.book.values())
    run.api.pause()
    clock[0] = t + 2 * STEP
    with venues.api() as api:
        fresh = FixtureRun(api, run.auth, tmp_path / "run.sqlite", wait=run.wait)
        try:
            fresh.start()
            f = fixture(-1, 5, t=clock[0], names=names, prior=journal(fresh.book))[3]
            assert fresh.review(f, clock[0] - 1000, dict.fromkeys(names, D(1))) == "exit"
            assert not fresh.book and not venues.positions
            assert len(venues.posts) == len(names) * 2
        finally:
            fresh.close()


@pytest.mark.parametrize("desk", [PROFILE], indirect=True)
def test_strong_reversal(desk, venues):
    run, review, names = desk
    assert review(0) == "open"
    assert review(1, -1, 100) == "exit"
    assert not venues.positions and not run.book
    with pytest.raises(ValueError):
        review(1, -1, 100)
    assert len(venues.posts) == 2 * len(names)


@pytest.mark.parametrize("desk", [PROFILE], indirect=True)
def test_same_reset(desk, venues):
    run, review, names = desk
    assert review(0) == "open" and review(1, -1) == "hold" and review(2) == "hold"
    assert all(leg["oppositeStreak"] == 0 for leg in run.book.values())
    assert len(venues.posts) == len(names)


def test_policy():
    from autosali.strategies.explore_review import Review

    rule = Review.parse(PROFILE)
    args = {
        "aligned": D(-4),
        "streak": 0,
        "strong": False,
        "reverse_net": D(-20),
        "alternative_net": D(7),
        "exit_cost": D(10),
    }
    assert rule.decide(**args) == (False, 1, "replacement-net")
    assert rule.decide(**(args | {"alternative_net": D(6)})) == (True, 1, "waiting")
    assert rule.decide(**(args | {"aligned": D(1)})) == (True, 0, "weak")
    for invalid in (
        {"oppositeConfirmations": True},
        {"weakSignalMayAdd": True},
        {"perSymbolBps": 2501},
    ):
        with pytest.raises(ValueError):
            Review.parse(PROFILE | invalid)


def test_at_fill_protection_lost(desk, venues):
    run, review, _ = desk
    old = venues.post

    def broken(req):
        resp = old(req)
        venues.protection.clear()
        return resp

    venues.post = broken
    with pytest.raises(ValueError, match="只减仓"):
        review(0)
    assert len(venues.posts) == 2 and venues.posts[1][1]["reduceOnly"]
    assert not run.book and not venues.positions and not run.pending()


def test_no_cross_environment(desk, venues):
    run, review, _ = desk
    run.api._source = "okx_demo"
    with pytest.raises(ValueError):
        review(0)
    with pytest.raises(ValueError):
        run.start()
    assert not venues.posts


def test_bad_account(desk, venues):
    _, review, _ = desk
    venues.data["account/config"][0]["perm"] = "read_only"
    with pytest.raises(ValueError):
        review(0)
    assert not venues.posts


def test_market_reconnect(desk, venues, clock):
    run, review, names = desk
    old = venues.transport.handler
    attempts = []

    def flaky(req):
        if req.url.path.endswith("/market/tickers"):
            attempts.append(clock[0])
            if len(attempts) < 3:
                raise httpx.ReadTimeout("fixture")
        return old(req)

    venues.transport.handler = flaky
    assert review(0) == "open"
    assert attempts == [t, t + 100, t + 350]
    assert len(venues.posts) == len(names)
    assert len(run.book) == len(names)


def test_unknown_other_exit(desk, venues):
    run, review, names = desk
    old = venues.post

    def fail(req):
        data = json.loads(req.content)
        resp = old(req)
        if data["instId"] == names[1]:
            venues.hide.add(names[1])
            raise httpx.ReadTimeout("fixture")
        return resp

    venues.post = fail
    assert review(0) == "pending"
    venues.protection.pop(names[0])
    assert run.protect()
    assert venues.posts[-1][1]["reduceOnly"]
    assert not run.recover()
    venues.hide.clear()
    assert run.recover() and not run.api._unknown
    assert set(run.book) == {names[1]}
    assert len(venues.posts) == 3
