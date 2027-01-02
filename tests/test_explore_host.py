"""真实宿主和模拟适配器，完全内存传输。"""

import json
from decimal import Decimal as D
from threading import Event
from types import SimpleNamespace as NS

import httpx
import pytest
import test_explore_transport as venue
from test_demo_api import response
from test_demo_modules import STEP, fixture, t
from test_explore import sample
from test_explore_transport import PROFILE

from autosali import demo_pair
from autosali import demo_portfolio as portfolio
from autosali.demo_session import DemoSession
from autosali.demo_session_orders import Account
from autosali.flow_directional import journal
from autosali.strategies import modules as m
from autosali.updates.payload import decode

exchange, clock, market, venues = venue.exchange, venue.clock, venue.market, venue.venues
PROFILE2 = {
    "maintainBps": 8000,
    "participationBps": 100,
    "stopBps": 60,
    "takeBps": 120,
    "normalSlipBps": 5,
    "urgentSlipBps": 10,
}


@pytest.fixture
def host(venues, clock, tmp_path, monkeypatch, pg_db, request):
    import test_demo_modules
    import test_explore

    param = getattr(request, "param", None)
    confirm = param in ("confirm", "levels")
    fixed = confirm or param == "fixed" or isinstance(param, tuple)
    seats, maximum, gross = param if isinstance(param, tuple) else (1, 1, 400)
    if confirm:
        seats, maximum = 5, 5
    start = t if fixed else t - getattr(request, "param", 0) * STEP
    if param == "levels":
        start = t - 12 * STEP  # 留足连续复评和反向退出窗口，保持签名截止点不变。
    monkeypatch.setattr(test_demo_modules, "t", start)
    monkeypatch.setattr(test_explore, "t", start)
    clock[0] = start - 100
    args = sample(adds=4)[0]
    mat, s, g = (args[k] for k in ("material", "registry", "grants"))
    mat.entries[3]["spec"] = s["entries"][1]["policy"]

    if fixed:
        from autosali.abi.explore import CONFIRMED, FIXED
        from autosali.strategies.contract import encode, sha

        row = s["entries"][0]
        row["policy"].update(
            maxPositions=maximum, floorBps=0, longProbBps=5001, shortProbBps=4999, tailBps=100
        )
        if confirm:
            row["policy"]["targetBps"] = 80
        row["module"].update(
            sizing=[m.DEFAULT],
            requires=sorted(m.FEATURES | {m.BOUNDED} | ({m.CONFIRM} if confirm else set())),
            policySha256=sha(encode(row["policy"])),
        )
        args["choice"]["module"] = sha(encode(row["module"]))

    def doc(role):
        item = decode(args[role][0]) | {"inventory": PROFILE2.copy(), "maxGrossBps": 9750}
        if fixed:
            del item["inventory"]
            item.update(operations=CONFIRMED if confirm else FIXED, maxAdds=0, maxGrossBps=gross)
            if role == "strategy":
                item["parent"] = args["choice"]["module"]
                if param == "levels":
                    item["existingIsolatedLeverage"] = [1, 2, 3]
        if role == "strategy":
            item["review"] = dict(PROFILE, perSymbolBps=80) if confirm else PROFILE
        return {"entries": [item], "revoked": [], "revision": 1}

    docs = [doc("strategy"), doc("model")]
    monkeypatch.setattr(m, "discover", lambda: (s, g, ("a", "b"), *docs))
    lib = m.Library(tmp_path / "modules.db")
    monkeypatch.setattr(m, "Library", lambda: lib)
    opt = lib.check(mat, start)[0][args["choice"]["module"]]
    assert opt.bounded if fixed else opt.offer()
    lib.select(lib.snapshot(), opt)
    choice = opt.frozen(m.DEFAULT) if fixed else args["choice"] | {"explore": opt.offer()}
    names = tuple(sorted(r["instId"] for r in venues.products))
    for row in venues.products:
        row.update(ctVal="1", minSz="1")
        if confirm:
            row.update(minSz="0.1", lotSz="0.1")
    previous = venues.transport.handler

    def send(req):
        if fixed and req.url.path.endswith("/account/leverage-info"):
            return response(
                [
                    {
                        "instId": req.url.params["instId"],
                        "mgnMode": "isolated",
                        "posSide": "net",
                        "lever": "1",
                    }
                ]
            )
        if (
            req.url.path.endswith("/public/instruments")
            and "x-simulated-trading" not in req.headers
        ):
            return response(venues.products)
        if req.method == "POST" and req.url.path.endswith("/trade/order"):
            body = json.loads(req.content)
            key = body["instId"]
            assert req.headers["x-simulated-trading"] == "1"
            if body["reduceOnly"]:
                for k, row in list(venues.protection.items()):
                    if row["instId"] == key and k != key:
                        del venues.protection[k]
            elif key in venues.positions:
                if getattr(venues, "reject_add", False):
                    return response(
                        [
                            {
                                "sCode": "51008",
                                "clOrdId": body["clOrdId"],
                                "ordId": "",
                                "sMsg": "fixture",
                            }
                        ],
                        "1",
                    )
                prior = venues.positions.pop(key)
                old = venues.protection.pop(key)
                reply = previous(req)
                venues.protection[old["algoClOrdId"]] = old
                pos = venues.positions[key]
                pos["pos"] = str(D(pos["pos"]) + D(prior["pos"]))
                pos["margin"] = str(abs(D(pos["pos"])) * 100)
                return reply
        return previous(req)

    venues.transport = httpx.MockTransport(send)
    with venues.api() as api:
        api.verify()
        feed = NS(
            materials=mat,
            suspend_journal=lambda: None,
            close=lambda: None,
            clock=lambda: (clock[0], 0),
            take_group=lambda f: f.target_ms - 1000,
            _show=lambda **kw: None,
            additional_bps=dict.fromkeys(names, D(1)),
        )
        monkeypatch.setattr(demo_pair, "FlowMarket", lambda **kw: feed)
        run = demo_pair.PairRun(
            api=api,
            root=tmp_path,
            version="example",
            manifest=mat.digest,
            seats=seats if fixed else 5,
            choice=choice,
        )
        api.start(public_input=True, target_percent=run.target, fifteen=run)
        session = DemoSession.__new__(DemoSession)
        session._active = Event()
        session._rechecks = None
        session._active.set()
        session._closing = Event()
        session._review = session._recovery = session._fast_finish = False
        session._fifteen = run
        session._original_legs = set()
        session._entry_proofs = {}
        session._binding = NS(
            executor=api, api=api, source="fixture", experiment=True, fixture=True
        )
        from autosali.demo_session_journal import Journal

        session._journal = Journal(pg_db[0], "inventory-test", fixture=True)
        assert session._journal.acquire() is None
        session._strategy = session._research = session._results = None
        session._stage = "account"
        session._state = {
            "book": {},
            "pending": None,
            "holding": None,
            "intentRecord": run.record(start),
            "fifteen": mat.digest,
        }
        session._view = {
            "verified": True,
            "startedAt": start,
            "threeMinute": True,
            "orders": [],
            "fills": [],
            "decisions": [],
        }
        session._view["state"] = "running"
        session._now = lambda: clock[0]

        def account():
            return Account.read(api, session._now, "fixture")

        def settle():
            for name, leg in list(session._state["book"].items()):
                if leg.get("pending"):
                    result = session._lookup(leg["pending"])
                    session._portfolio_leg(name, portfolio.scoped(account(), name), result, [])

        def tick(index, side=1, vol=300, review_only=False):
            now = clock[0] = start + index * STEP
            api.verify()
            book = session._state["book"]
            feed.funding_window_ms = (now, now + STEP)
            feed.published = fixture(side, 5, t=now, names=names, prior=journal(book))[3]
            feed.inventory_tape = (
                now,
                dict.fromkeys(names, [(100, 100, 100, 100, vol, 10000, 1)] * 61),
            )
            run._progress = {"issuedMs": now}
            if book:
                run.review_due(session, account(), set(book), blocked=False)
                settle()
            if review_only:
                return session._state["book"]
            for _ in range(6):
                run.step(session, account())
                settle()
            return session._state["book"]

        yield NS(
            tick=tick,
            session=session,
            account=account,
            run=run,
            settle=settle,
            docs=docs,
            lib=lib,
            mat=mat,
            choice=choice,
        )
        session._journal.release()
        run.close()


@pytest.mark.postgres
def test_host(host, venues):
    book = host.tick(0)
    assert book, host.session._view
    assert len(book) == len(venues.products)
    assert all(not x.get("pending") for x in book.values())
    book = host.tick(1, vol=10000)
    assert book and all(x.get("adds") == 1 for x in book.values()), host.session._view
    assert all(len(x["holding"]["parts"]) == 2 for x in book.values())
    assert host.tick(2, -1)
    assert not host.tick(3, -1) and not venues.positions


@pytest.mark.postgres
def test_changed_permission_cannot_downgrade(host):
    from autosali.settings import Rejected

    choice = host.choice
    assert host.lib.load(host.mat, t, choice).offer() == choice["explore"]
    with pytest.raises(Rejected):
        host.lib.load(host.mat, t, choice | {"explore": choice["explore"] | {"adds": 1}})
    host.docs[0]["revision"] = 2
    host.docs[0]["entries"][0]["inventory"]["stopBps"] = 30
    with pytest.raises(Rejected):
        host.lib.load(host.mat, t, choice)
    ordinary = {k: v for k, v in choice.items() if k != "explore"}
    assert host.lib.load(host.mat, t, ordinary).offer() is None
    host.lib.select(host.lib.snapshot(), None, rollback=True)
    with pytest.raises(Rejected):
        host.lib.load(host.mat, t, ordinary)


@pytest.mark.postgres
def test_partial_entry_never_topped_up(host, venues):
    venues.partial = True
    book = host.tick(0)
    assert book and all(x["partialEntry"] for x in book.values())
    venues.partial = False
    count = len(venues.posts)
    assert host.tick(1, vol=10000)
    assert len(venues.posts) == count


@pytest.mark.postgres
def test_added_stops_and_persistence(host, venues, pg_db, clock):
    from autosali.demo_session_journal import Journal

    assert host.tick(0, -1)
    book = host.tick(1, -1, vol=10000)
    assert book and all(x["adds"] == 1 for x in book.values())
    host.session._journal.release()
    j = host.session._journal = Journal(pg_db[0], "inventory-test", fixture=True)
    assert j.acquire()["book"] == book
    name = next(iter(book))
    acc = portfolio.scoped(host.account(), name)
    held = book[name]["holding"]
    assert acc.covered(held, clock[0])
    acc.stops.pop()
    assert not acc.covered(held, clock[0])
    venues.protection.pop(name)
    host.session._portfolio_leg(name, portfolio.scoped(host.account(), name), None, [])
    host.settle()
    assert name not in venues.positions and venues.posts[-1][1]["reduceOnly"]
    assert len(venues.positions) == len(book) - 1


def test_friction_and_room():
    from autosali.strategies.inventory import Opportunity, allocate

    choices = [
        Opportunity(s, h, D(100), D(f), D(-1), D(1), D(1), D(r))
        for s, h, f, r in [("X", False, 3, 100), ("Y", False, 2, 100), ("Z", True, 10, 5)]
    ]
    assert allocate(choices, D(20), 1) == {"Z": 5, "Y": 15}
    assert allocate(choices, D(0), 3) == {}


@pytest.mark.postgres
def test_minimum_and_maintain(host, venues):
    from dataclasses import replace

    from autosali.flow_inventory import evaluate

    book = host.tick(0, vol=100)
    assert book and all(abs(D(leg["holding"]["net"])) == 1 for leg in book.values())
    assert host.tick(1, vol=10000, review_only=True)
    account = host.account()
    orders = host.run.orders
    current = host.session._state["book"]
    for key, pos in account.positions.items():
        account.positions[key] = replace(
            pos, margin=account.balance.equity * D(".8") / len(current)
        )
    orders.sent = {}
    orders.attempts = set()
    orders.frozen_plan = None
    from collections import Counter

    market = orders._market(
        host.session, account, host.run.market.published, host.run.market.additional_bps
    )
    evaluate(
        orders,
        account,
        current,
        market,
        host.run.market.additional_bps,
        t + STEP,
        dict.fromkeys(book, 1),
        Counter(),
    )
    assert orders.caps == {}
    orders.frozen_plan = None
    evaluate(
        orders,
        host.account(),
        current,
        market,
        host.run.market.additional_bps,
        t + STEP,
        dict.fromkeys(book, 1),
        Counter(),
    )
    assert set(orders.caps) == set(book)


@pytest.mark.postgres
def test_rejected_add_restores_budget(host, venues):
    book = host.tick(0)
    assert book
    prior = {s: (leg["reserve"], leg["lastIncrease"]) for s, leg in book.items()}
    venues.reject_add = True
    result = host.tick(1, vol=10000)
    assert set(result) == set(book)
    assert all(
        x["report"] == "rejected" and not x["adds"] and not x["pending"] for x in result.values()
    )
    assert prior == {s: (leg["reserve"], leg["lastIncrease"]) for s, leg in result.items()}


@pytest.mark.postgres
@pytest.mark.parametrize("host", [12], indirect=True)
def test_inventory_renews_only_with_new_evidence(host, venues):
    book = host.tick(0)
    assert book
    original = {s: leg["holding"]["clOrdId"] for s, leg in book.items()}
    for n in range(1, 12):
        book = host.tick(n, review_only=True)
        assert {s: leg["holding"]["clOrdId"] for s, leg in book.items()} == original
        assert all(
            leg["extensions"] == n
            and leg["lastTarget"] == t + (n - 12) * STEP
            and leg["holding"]["exitAt"] == leg["lastTarget"] + STEP
            for leg in book.values()
        )
    assert len(venues.posts) == len(book)
    assert host.tick(12, -1, review_only=True)
    assert not host.tick(13, -1, review_only=True)
    assert not venues.positions and all(x[1]["reduceOnly"] for x in venues.posts[len(original) :])


@pytest.mark.postgres
@pytest.mark.parametrize("fault", ["stale", "blocked", "stop", "legacy"])
def test_tenth_review_is_not_automatic(host, venues, clock, monkeypatch, fault):
    book = host.tick(0)
    assert book
    for leg in book.values():
        leg["extensions"] = 9
    clock[0] = t + STEP
    host.run.api.verify()
    host.run._progress = {"issuedMs": clock[0]}
    if fault == "legacy":
        monkeypatch.setattr(host.run, "exploration", None)
    if fault == "stop":
        for pos in venues.positions.values():
            pos["markPx"] = "99.4"
        assert not host.tick(1, review_only=True)
    else:
        monkeypatch.setattr(host.run.orders, "step", lambda *args, **kw: ())
        host.run.review_due(host.session, host.account(), set(book), blocked=fault == "blocked")
        host.settle()
    assert not venues.positions


@pytest.mark.postgres
@pytest.mark.parametrize("host", [6], indirect=True)
def test_inventory_four_adds_only(host, venues):
    book = host.tick(0, vol=100)
    assert book
    for n in range(1, 5):
        book = host.tick(n, vol=10000)
        assert book and all(x["adds"] == n for x in book.values())
    count = len(venues.posts)
    book = host.tick(5, vol=10000)
    assert book and all(len(x["holding"]["parts"]) == 5 for x in book.values())
    assert len(venues.posts) == count


@pytest.mark.postgres
def test_inventory_cost_ceiling_blocks_entries_and_adds(host, venues):
    fees = host.run.market.additional_bps
    host.run.market.additional_bps = dict.fromkeys(fees, D(65))
    assert not host.tick(0) and not venues.posts
    host.run.market.additional_bps = fees
    assert host.tick(1, vol=100)
    count = len(venues.posts)
    host.run.market.additional_bps = dict.fromkeys(fees, D(65))
    book = host.tick(2, vol=10000)
    assert book and all(x["adds"] == 0 for x in book.values())
    assert len(venues.posts) == count


@pytest.mark.postgres
@pytest.mark.parametrize("host", ["fixed"], indirect=True)
def test_fixed_one_seat(host, venues):
    from autosali.settings import Rejected

    assert host.run.target == 5 and host.run.exploration is None
    assert host.choice["bounded"]["targetBps"] == 400
    assert host.choice["bounded"]["deficitBps"] == 60
    stripped = {k: v for k, v in host.choice.items() if k != "bounded"}
    for bad in (stripped, host.choice | {"budget": m.CASH}):
        with pytest.raises(Rejected):
            host.lib.load(host.mat, t, bad)
    book = host.tick(0)
    assert len(book) == len(venues.posts) == 1, (host.session._view, host.run.orders.screen)
    leg = next(iter(book.values()))
    assert leg["leverage"] == 1 and not leg.get("pending") and venues.protection
    body = venues.posts[0][1]
    assert D(body["sz"]) * D(body["px"]) <= host.account().balance.equity * D(".04")
    book = host.tick(1)
    assert book and len(venues.posts) == 1
    assert host.tick(2, -1)
    assert not host.tick(3, -1, review_only=True) and not venues.positions


@pytest.mark.postgres
@pytest.mark.parametrize("host", ["fixed"], indirect=True)
def test_bounded_requires_both_grants_and_strictest_deficit(host, venues):
    from autosali.abi.explore import BASE
    from autosali.settings import Rejected

    _, model = host.docs
    model["revision"] += 1
    model["entries"][0]["maxDeficitBps"] = 0
    key = host.choice["module"]
    updated = host.lib.check(host.mat, t)[0][key]
    assert updated.bounded.loss_bps == 0
    with pytest.raises(Rejected):
        host.lib.load(host.mat, t, host.choice)
    model["revision"] += 1
    model["entries"][0]["operations"] = sorted(BASE)
    assert key not in host.lib.check(host.mat, t)[0]
    assert not venues.posts


@pytest.mark.postgres
@pytest.mark.parametrize("five", [True])
@pytest.mark.parametrize("host", [(5, 5, 2000), (2, 5, 2000), (5, 5, 600)], indirect=True)
@pytest.mark.parametrize("side", [1, -1])
def test_bounded_seats(host, venues, five, side):
    offer = host.choice["bounded"]
    assert offer["maxSeats"] == 5
    assert len(venues.products) == 5
    names = sorted(x["instId"] for x in venues.products)
    for name in names[1:]:
        venues.quotes[name] = {"bidSz": "0"}
    assert set(host.tick(0, side)) == {names[0]}
    venues.quotes.clear()
    book = host.tick(1, side)
    assert len(book) == (2 if offer["grossBps"] == 600 else host.run.seats), (
        host.run.orders.screen,
        host.session._view,
    )
    assert len(venues.posts) == len(book) == len(venues.protection)
    assert len({body["instId"] for _, body in venues.posts}) == len(book)
    assert all(body["side"] == ("buy" if side > 0 else "sell") for _, body in venues.posts)
    amounts = [D(b["sz"]) * max(D(100), D(b["px"])) for _, b in venues.posts]
    equity = host.account().balance.equity
    assert max(amounts) <= equity * D(".04")
    assert sum(amounts) <= equity * min(host.run.seats * 400, offer["grossBps"]) / 10000


@pytest.mark.postgres
@pytest.mark.parametrize("five", [True])
@pytest.mark.parametrize("host", [(5, 5, 2000)], indirect=True)
def test_bounded_mixed_side_rejection(host, venues, five):
    names = sorted(x["instId"] for x in venues.products)
    sides = {s: (1 if i % 2 else -1) for i, s in enumerate(names)}
    old = venues.transport.handler

    def send(req):
        if (
            req.url.path.endswith("/account/leverage-info")
            and req.url.params.get("instId") == names[0]
        ):
            return response(
                [{"instId": names[0], "mgnMode": "isolated", "posSide": "net", "lever": "2"}]
            )
        return old(req)

    venues.transport.handler = send
    book = host.tick(0, sides)
    assert set(book) == set(names[1:])
    assert len(venues.posts) == 4
    assert all(D(leg["holding"]["net"]) * sides[s] > 0 for s, leg in book.items())


@pytest.mark.postgres
@pytest.mark.parametrize("five", [True])
@pytest.mark.parametrize("host", [(5, 5, 2000)], indirect=True)
def test_bounded_unknown_blocks_new_risk(host, venues, five):
    venues.unknown = min(x["instId"] for x in venues.products)
    host.tick(0, review_only=True)
    host.run.step(host.session, host.account())
    for _ in range(3):
        host.run.step(host.session, host.account())
    assert len(venues.posts) == 1
    body = venues.posts[0][1]
    assert body["instId"] == venues.unknown
    assert body["clOrdId"] in host.run.api._unresolved_ids


def test_remaining_cap_rechecked_from_latest_equity():
    from autosali.okx.demo import DemoAPI, EntryCheck

    run = NS(
        seats=5,
        rule=NS(targetBps=400),
        bounded=NS(gross_bps=600, review=NS(perSymbolBps=400)),
    )
    api = NS(_fifteen=run)
    account = NS(balance=NS(equity=D(10000)))
    used = NS(notional=D(390))
    assert DemoAPI._entry_cap(api, "B", account, {"A": {}}, used) == 210
    account.balance.equity = D(8000)
    assert DemoAPI._entry_cap(api, "B", account, {"A": {}}, used) == 112
    with pytest.raises(EntryCheck):
        DemoAPI._entry_cap(api, "A", account, {"A": {}}, used)
    account.balance.equity = D(6500)
    with pytest.raises(EntryCheck):
        DemoAPI._entry_cap(api, "B", account, {"A": {}}, used)


@pytest.mark.postgres
@pytest.mark.parametrize("host", ["confirm"], indirect=True)
@pytest.mark.parametrize(
    "case",
    [
        "long",
        "short",
        "native",
        "against",
        "low",
        "tail",
        "cost",
        "capacity",
        "tie",
        "unlisted",
        "rejected",
    ],
)
def test_same_grid_confirmation(host, venues, case, monkeypatch):
    from autosali.abi import group_host

    original = group_host._group
    names = sorted(x["instId"] for x in venues.products)
    side = -1 if case == "short" else 1

    def group(row, receipt, spec):
        # 在合成预测登记前调整输入，保持真实的整组核对和有效期。
        if case not in ("native", "rejected") or receipt.symbol != names[-1]:
            row["prob15"] = 0.3 if side > 0 else 0.7
        if case == "unlisted" and receipt.symbol == names[0]:
            row.update(prob30=0.4)
        if case == "against":
            row.update(mean30=-5, direction30=-1)
        if case == "low":
            row.update(prob30=0.4)
        if case == "tie":
            row.update(prob30=0.5)
        if case == "tail":
            row.update(lo15=-101)
        if case == "cost":
            row.update(exit_risk=1)
        if case == "capacity":
            row.update(capacity_q10_usdt_0=1)
        return original(row, receipt, spec)

    if case in ("unlisted", "rejected"):
        old = venues.transport.handler

        def send(req):
            if case == "unlisted" and req.url.path.endswith("/account/instruments"):
                return response([r for r in venues.products if r["instId"] == names[0]])
            if (
                case == "rejected"
                and req.url.path.endswith("/account/leverage-info")
                and req.url.params.get("instId") == names[-1]
            ):
                return response(
                    [
                        {
                            "instId": names[-1],
                            "mgnMode": "isolated",
                            "posSide": "net",
                            "lever": "2",
                        }
                    ]
                )
            return old(req)

        venues.transport.handler = send
    monkeypatch.setattr(group_host, "_group", group)
    book = host.tick(0, side)
    if case in ("long", "short", "native"):
        assert len(book) == len(venues.posts) == len(venues.protection) == 1, host.run.orders.screen
        assert venues.posts[0][1]["side"] == ("buy" if side > 0 else "sell")
        body = venues.posts[0][1]
        assert D(body["sz"]) * max(D(body["px"]), 100) <= host.account().balance.equity * D(".008")
        if case == "native":
            assert set(book) == {names[-1]}
    else:
        assert not book and not venues.posts


def test_confirmation_same_clock_only():
    from autosali.settings import Rejected

    f = fixture(1, 5)[3]
    group = f.groups[0]
    first, confirm, *_ = group.require_current(target_ms=t, now_ms=t)
    assert first.target_ms == confirm.target_ms == t
    assert first.symbol == confirm.symbol
    assert first.input_sha256 == confirm.input_sha256 == f.input_sha256
    assert confirm.horizon_seconds == 1800 and confirm.end_ms > group.expires_ms
    for target, now in ((t, t + STEP), (t + STEP, t + STEP), (t, group.receipt.received_ms - 1)):
        with pytest.raises(Rejected):
            group.require_current(target_ms=target, now_ms=now)


@pytest.mark.postgres
@pytest.mark.parametrize("host", ["confirm"], indirect=True)
@pytest.mark.parametrize("issuer", [0, 1])
def test_same_grid_requires_both_signatures(host, issuer):
    from autosali.abi.explore import FIXED

    doc = host.docs[issuer]
    doc["revision"] += 1
    doc["entries"][0]["operations"] = FIXED
    assert host.choice["module"] not in host.lib.check(host.mat, t)[0]


@pytest.mark.postgres
@pytest.mark.parametrize("host", [(5, 5, 2000)], indirect=True)
def test_legacy_does_not_confirm(host, venues, monkeypatch):
    from autosali.abi import group_host

    original = group_host._group

    def conflict(row, receipt, spec):
        row.update(prob15=0.3)
        return original(row, receipt, spec)

    monkeypatch.setattr(group_host, "_group", conflict)
    assert not host.tick(0)
    assert not venues.posts


@pytest.mark.postgres
@pytest.mark.parametrize("host", ["levels", "confirm"], indirect=True)
@pytest.mark.parametrize("lever", ["1", "2", "3", "4", "1.5"])
@pytest.mark.parametrize("side", [1, -1])
def test_existing_isolated_levels(host, venues, lever, side):
    offer = host.choice["bounded"]
    enabled = "existingIsolatedLeverage" in offer
    old = venues.transport.handler

    def handle(req):
        assert not req.url.path.endswith("set-leverage")
        if req.url.path.endswith("/account/leverage-info"):
            return response(
                [
                    {
                        "instId": req.url.params["instId"],
                        "mgnMode": "isolated",
                        "posSide": "net",
                        "lever": lever,
                    }
                ]
            )
        result = old(req)
        if req.method == "POST" and req.url.path.endswith("/trade/order"):
            body = json.loads(req.content)
            if not body["reduceOnly"]:
                venues.positions[body["instId"]]["margin"] = str(D(body["sz"]) * 100 / D(lever))
        return result

    venues.transport.handler = handle
    book = host.tick(0, side)
    if lever == "1" or (enabled and lever in ("2", "3")):
        assert len(book) == len(venues.protection) == len(venues.posts) == 4, host.run.orders.screen
        assert all(leg["leverage"] == int(lever) for leg in book.values())
        amounts = [D(r["sz"]) * max(D(100), D(r["px"])) for _, r in venues.posts]
        assert max(amounts) <= host.account().balance.equity * D(".008")
        assert sum(amounts) <= host.account().balance.equity * D(".04")
        assert all(D(r["sz"]) == (D(".7") if side > 0 else D(".8")) for _, r in venues.posts), (
            amounts
        )
        if enabled and lever == "3":
            account = host.account()
            for name, leg in book.items():
                reserve = leg["reserve"]
                amount = D(reserve["notional"])
                assert amount / 3 <= D(reserve["margin"]) <= amount / 3 + amount * D(".001")
                assert account.positions[name].margin == abs(D(leg["holding"]["net"])) * 100 / 3
                assert venues.protection[name]["reduceOnly"] == "true"
            for grid in range(1, 13):
                held = host.tick(grid, side)
                assert set(held) == set(book) and len(venues.posts) == 4
                assert all(leg["extensions"] == grid for leg in held.values())
            assert host.tick(13, -side)
            assert not host.tick(14, -side, review_only=True)
            assert len(venues.posts) == 8 and all(
                body["reduceOnly"] for _, body in venues.posts[4:]
            )
            assert not venues.positions and not venues.protection
    else:
        assert not venues.posts and not book


@pytest.mark.postgres
@pytest.mark.parametrize("host", ["levels"], indirect=True)
def test_levels_confirmation_frozen(host):
    from autosali.settings import Rejected

    assert host.choice["bounded"]["existingIsolatedLeverage"] == [1, 2, 3]
    for levels in ([1, 2], [True, 2, 3], [1, 2, 4], [], [3, 1], [1, 1], None):
        altered = host.choice["bounded"].copy()
        if levels is None:
            del altered["existingIsolatedLeverage"]
        else:
            altered["existingIsolatedLeverage"] = levels
        with pytest.raises(Rejected):
            host.lib.load(host.mat, t, host.choice | {"bounded": altered})


def test_level_format():
    for levels in ([1, 2, 3], [1], [2], [3], [1, 3]):
        assert m.valid_levels(levels)
    for levels in ([True], [1.0], [2, 1], [], [0], [4], [1, 2, 2], "3"):
        assert not m.valid_levels(levels)


@pytest.mark.postgres
@pytest.mark.parametrize("host", ["levels"], indirect=True)
@pytest.mark.parametrize("issuer", [0, 1])
def test_existing_requires_unchanged_scope(host, venues, issuer):
    from autosali.settings import Rejected

    doc = host.docs[issuer]
    item = doc["entries"][0]
    for add in (
        [{"existingIsolatedLeverage": [1, 2, 3]}]
        if issuer
        else [
            {"existingIsolatedLeverage": [1]},
            {"existingIsolatedLeverage": [3, 2]},
            {"maxGrossBps": 401},
            {"maxDeficitBps": 61},
        ]
    ):
        doc["entries"] = [item | add]
        doc["revision"] += 1
        with pytest.raises(Rejected):
            host.lib.load(host.mat, t, host.choice)
    doc["entries"] = []
    doc["revision"] += 1
    with pytest.raises(Rejected):
        host.lib.load(host.mat, t, host.choice)
    assert not venues.posts


@pytest.mark.postgres
@pytest.mark.parametrize("host", ["confirm"], indirect=True)
def test_expiry_not_timer(host, venues):
    evidence = []
    close = host.session._close_leg

    def record(symbol, account, held, reason):
        evidence.append(reason)
        return close(symbol, account, held, reason)

    host.session._close_leg = record
    assert host.tick(0)
    assert host.tick(1) and host.tick(2)
    assert not evidence
    assert not host.tick(3, review_only=True)
    assert evidence and all("授权不能覆盖下一轮" in x for x in evidence)
    assert not venues.positions


@pytest.mark.postgres
@pytest.mark.parametrize("host", ["levels"], indirect=True)
@pytest.mark.parametrize(
    "fault",
    [
        "quote",
        "capacity",
        "protection",
        "stop",
        "single",
        "aggregate",
        "unknown",
        "wrong_pin",
        "settled_old",
        "settled_fresh",
        "old_pending",
        "available",
        "late_protection",
        "new_signal",
        "missing_forecast",
    ],
)
def test_bounded_isolated_review(host, venues, clock, fault):
    from autosali.demo_session import exploration

    run, session = host.run, host.session
    assert len(host.tick(0)) == 4
    session._view["pairManifest"] = host.mat.digest
    session._state["bookContract"] = exploration.CONTRACT
    session._proofs = {}
    session._receipt_faults = {}
    session._read_account = host.account
    session._account = lambda account: None
    session.snapshot = lambda: None
    before = session._state["book"]
    names = sorted(before)
    bad = names[0]
    now = run.bounded.target + STEP
    feed = run.market
    feed.funding_window_ms = (now, now + STEP)
    feed.step = lambda prior: {
        "issuedMs": now,
        "mature": 96,
        "pool": 4,
        "ready": 4,
        "reason": "fixture",
    }
    if fault in ("settled_old", "settled_fresh", "old_pending", "new_signal"):
        clock[0] = now - (10000 if fault in ("old_pending", "settled_old") else 70000)
        venues.protection.pop(bad)
        session._portfolio_leg(bad, portfolio.scoped(host.account(), bad), None, [])
        if fault != "old_pending":
            host.settle()
            assert len(session._state["book"]) == 3
    prior = session._state["book"] if fault in ("settled_fresh", "new_signal") else before
    if fault == "wrong_pin":
        prior = {s: before[s] for s in names[1:]}
    feed.published = fixture(
        1,
        5,
        t=now,
        names=tuple(sorted(prior)) if fault == "settled_fresh" else tuple(names),
        prior=journal(prior),
        capacity={bad: 1} if fault == "capacity" else None,
    )[3]
    clock[0] = now
    if fault == "late_protection":
        original_step = run.orders.step

        def step(session, account, **kw):
            run.orders.step = original_step
            exits = original_step(session, account, **kw)
            assert exits == ()
            account.stops = [s for s in account.stops if s["instId"] != bad]
            return exits

        run.orders.step = step
    if fault == "missing_forecast":
        feed.published = None
        venues.protection.pop(bad)
    if fault == "quote":
        venues.quotes[bad] = {"bidSz": "0"}
    if fault in ("protection", "unknown", "available"):
        venues.protection.pop(bad)
    if fault == "stop":
        venues.positions[bad]["markPx"] = "98"
    if fault in ("single", "aggregate", "wrong_pin"):
        session._save(
            leg=bad,
            reserve=before[bad]["reserve"] | {"normal": "251" if fault == "aggregate" else "55"},
        )
    if fault == "unknown":
        session._review = True
    if fault == "available":
        from dataclasses import replace

        account = host.account()
        session._read_account = lambda: replace(
            account, balance=replace(account.balance, available=D(0))
        )
    session._portfolio_tick()
    after = session._state["book"]
    assert all(body["reduceOnly"] for _, body in venues.posts[4:])
    if fault in (
        "aggregate",
        "unknown",
        "wrong_pin",
        "settled_old",
        "old_pending",
        "available",
        "missing_forecast",
    ):
        assert all(leg["holding"]["exitAt"] == now for leg in after.values())
        return
    if fault not in ("settled_fresh", "new_signal"):
        assert [s for s in names if after[s].get("pending")] == [bad]
        assert run.orders.original.keys() == before.keys()
    assert len(venues.posts) == 5
    assert all(after[s]["holding"]["exitAt"] == now + STEP for s in names[1:])
    assert set(venues.positions) == set(names[1:])
    session._portfolio_tick()
    if fault == "new_signal":
        # 上一格已结算，新格以三仓账本签发，第四币有独立新信号才会重新入选。
        assert len(venues.posts) == 6
        assert venues.posts[-1][1]["instId"] == bad and not venues.posts[-1][1]["reduceOnly"]
        return
    assert set(session._state["book"]) == set(names[1:])
    assert len(venues.posts) == 5


@pytest.mark.postgres
@pytest.mark.parametrize("host", ["levels"], indirect=True)
@pytest.mark.parametrize("handoff", ["settled", "pending", "late", "unknown"])
def test_bounded_journal_handoff(host, venues, clock, handoff, monkeypatch):
    """用实际行情库存交接和宿主轮询，模拟签发前单币减仓、到账与超时。"""
    from threading import Lock

    from autosali.demo_session import exploration
    from autosali.flow_market import FlowMarket
    from autosali.settings import Rejected

    run, session = host.run, host.session
    book = host.tick(0)
    names = sorted(book)
    assert len(names) == 4
    bad = names[0]
    target = run.bounded.target + STEP
    clock[0] = target - 10000
    session._view["pairManifest"] = host.mat.digest
    session._state["bookContract"] = exploration.CONTRACT
    session._proofs = {}
    session._receipt_faults = {}
    session._read_account = host.account
    session._account = lambda account: None
    session.snapshot = lambda: None
    feed = run.market
    market = FlowMarket.__new__(FlowMarket)
    market._lock, market._stop, market._journal_ready = Lock(), Event(), Event()
    market._thread = object()
    market._feed = feed
    market._price = (0, {}, None)
    market._last_round = None
    market._status = {"mature": 96, "pool": 4, "ready": 4, "reason": "fixture"}
    feed.step = market.step
    feed.published = None
    feed.suspend_journal = market.suspend_journal
    run.poll(session)
    assert market._journal[0] == journal(book)
    session._save(leg=bad, reserve=book[bad]["reserve"] | {"normal": "55"})
    session._portfolio_tick()
    assert session._state["book"][bad]["pending"]["state"] == "accepted"
    assert market._journal is None
    clock[0] = target - 5000

    def settle_during_wait(timeout):
        assert 0 < timeout < 5
        if handoff == "pending":
            return False
        clock[0] = target - 4500
        if handoff == "unknown":
            host.settle()
            assert len(session._state["book"]) == 3
            run.api._unknown = True
            run.poll(session)
            assert market._journal is None and not market._journal_ready.is_set()
            return False
        session._portfolio_tick()
        assert market._journal_ready.is_set()
        assert len(session._state["book"]) == 3
        if handoff == "late":
            clock[0] = target
        return True

    monkeypatch.setattr(market._journal_ready, "wait", settle_during_wait)
    if handoff != "settled":
        with pytest.raises(Rejected):
            market._issue_journal(target)
        assert len(venues.posts) == 5
        return
    prior = market._issue_journal(target)
    assert prior == journal(session._state["book"]) and prior != journal(book)
    feed.funding_window_ms = (target, target + STEP)
    feed.published = fixture(1, 5, t=target, names=tuple(names[1:]), prior=prior)[3]
    market._price = (target, feed.additional_bps, feed.published)
    clock[0] = target
    session._portfolio_tick()
    assert all(session._state["book"][s]["holding"]["exitAt"] == target + STEP for s in names[1:])
    assert len(venues.posts) == 5
