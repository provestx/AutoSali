"""逐格候选至模拟委托。所有账户、报价、时钟和传输均在隔离环境中。"""

from decimal import Decimal as D

import pytest
import test_explore_host as venue
from test_demo_api import response

exchange, clock, market, venues, host = (
    venue.exchange,
    venue.clock,
    venue.market,
    venue.venues,
    venue.host,
)


@pytest.mark.postgres
@pytest.mark.parametrize("case", ["tick", "minimum", "stale", "fee", "step"])
def test_reprice(host, venues, clock, case):
    old = venues.transport.handler
    a, b, c, out = sorted(x["instId"] for x in venues.products)
    venues.quotes[out] = {"bidSz": "0"}
    requests = []
    evidence = []
    save = host.session._save

    def capture(*events, **kw):
        evidence.extend(x for x in events if x["kind"] == "risk")
        return save(*events, **kw)

    host.session._save = capture

    def send(req):
        if req.url.path.endswith("/market/books"):
            name = req.url.params["instId"]
            requests.append(name)
            stale = case == "stale" and name == a
            ask = "100.021" if case == "step" and name == a else "100.02"
            return response(
                [
                    {
                        "asks": [[ask, "10", "0", "1"]],
                        "bids": [["99.99", "10", "0", "1"]],
                        "ts": str(clock[0] - (6000 if stale else 0)),
                    }
                ]
            )
        if (
            case == "fee"
            and req.url.path.endswith("/account/trade-fee")
            and req.url.params["instFamily"] == a.removesuffix("-SWAP")
        ):
            return response(
                [{"instType": "SWAP", "feeGroup": [{"groupId": "4", "taker": "-0.0006"}]}]
            )
        return old(req)

    venues.transport.handler = send
    book = host.tick(0, vol=100 if case == "minimum" else 300)
    assert len(host.run.orders.frozen_plan) == 3
    assert len(requests) == len(set(requests)) == 3
    if case == "minimum":
        assert not book and not venues.posts
        assert len([x for x in evidence if "最小张数" in x["reason"]]) == 3
        assert host.run.orders.done
        return
    if case != "tick":
        assert a not in book and len(evidence) == 1
        assert evidence[0]["instId"] == a
    assert set(book) == ({a, b, c} if case == "tick" else {b, c})
    assert len(venues.posts) == len(book)
    for _, body in venues.posts:
        assert body["reduceOnly"] is False
        assert D(body["sz"]) == 2 and D(body["px"]) == D("100.07")
        assert D(body["sz"]) * D(body["px"]) <= host.run.orders.frozen_plan[body["instId"]]


def test_local_snapshot(tmp_path):
    from pathlib import Path
    from runpy import run_path

    from autosali.flow_market_tape import Tape
    from autosali.strategies.contract import encode
    from autosali.updates.payload import sha

    inspect = run_path(str(Path(__file__).parents[1] / "scripts/check_entry_snapshot.py"))
    tape = Tape(tmp_path, "b" * 64)
    t = venue.t
    name = "BTC-USDT-SWAP"
    raw = encode({"targetMs": t, "members": [name]})
    path = tape.archive / f"example.{t}.forecast.json"
    path.write_bytes(raw)
    tape.record(
        t,
        sha(raw),
        {name: 1000},
        {name: {"tickSz": "0.01", "lotSz": "1", "minSz": "1", "ctVal": "1"}},
    )
    tape.advance(t, encode({"market": {"t": t // 60000}}))
    specs, report = inspect["inspect"](tape.root, t)
    assert report["已核对估值"]
    result = inspect["compare"](
        specs,
        {
            "symbol": name,
            "side": "long",
            "amount": "300.18",
            "firstUnits": "3",
            "secondMark": "100",
            "secondEdge": "100.02",
            "otherUnits": "3",
        },
    )
    assert result["原拟金额超额"] and result["收紧后张数"] == "2"
    path.write_bytes(b"{}")
    with pytest.raises(ValueError):
        inspect["inspect"](tape.root, t)


def test_consuming_fresh_price_does_not_reject_aged_first_snapshot():
    """旧报价在定价中自然变老，不应抛掉仍有效的第二报价。"""
    from types import SimpleNamespace as NS

    from autosali.flow_directional import Directional
    from autosali.settings import Rejected

    now = 1000
    name = "BTC-USDT-SWAP"
    row = {"instId": name, "side": "long"}
    q = NS(at_ms=now, symbol=name)
    session = NS(_state={"book": {}})
    run = NS(rule=NS(targetBps=400), seats=5, _ready=lambda _: True)
    orders = Directional(run)
    orders._last = now
    orders._clock = lambda _: now
    orders.cap = NS(scope="okx-demo")
    i = NS(action="enter", side="long")
    consumed = []
    orders.round = NS(
        decisions={name: NS(intent=i)},
        validate=lambda *args, **kw: None,
        consume=lambda *args, **kw: consumed.append(args),
    )
    orders._armed = (session, {}, row.copy(), q, now)
    orders._priced = False
    assert orders.preflight(row, now, {}) == "long"
    now += 5500
    with pytest.raises(Rejected):
        orders.preflight(row, now, {})
    orders._priced = True
    orders._priced_at = now - 100
    with pytest.raises(Rejected):
        orders.consume({**row, "side": "short"}, now, {})
    assert not consumed
    assert orders.consume(row, now, {}) == "long"
    assert len(consumed) == 1 and orders._armed is None
    orders._armed = (session, {}, row.copy(), q, 1000)
    now += 5000
    with pytest.raises(Rejected):
        orders.consume(row, now, {})
    assert len(consumed) == 1


@pytest.mark.parametrize("rows", [[], [{"instId": "BTC-USDT-SWAP", "state": "suspend"}]])
def test_empty_or_ineligible_single_contract_is_named_local_refusal(exchange, rows):
    from test_demo_api import ENTRY

    from autosali.okx.demo import EntryCheck

    with exchange.api() as api:
        api.start()
        exchange.data["public/instruments"] = rows
        with pytest.raises(EntryCheck) as e:
            api.place(ENTRY)
        assert e.value.diagnostic == "entry_catalog"
        assert not exchange.posts and api._running and api._verified and not api._unknown


@pytest.mark.parametrize("side", [1, -1])
def test_full_spread_once_with_adverse_limit_floor(side):
    from types import SimpleNamespace as NS

    from autosali.flow_directional import repriced_cost

    order = NS(side=side, price=D(100), signal=NS(terms=NS(mark=D(100))))
    # 3 持续风险 + 2 缓冲 + 10 费用 + 6 全价差 + 2 冲击。
    assert repriced_cost(D(3), D(5), D(6), D(3), order) == 23
    assert repriced_cost(D(3), D(5), D(6), D(8), order) == 31
    order.price += side * D(".10")
    assert repriced_cost(D(3), D(5), D(6), D(3), order) == 35 + side * D(".01")


@pytest.mark.postgres
@pytest.mark.parametrize("side", [1, -1])
def test_entry_uses_own_side_but_exit_still_limits_size(host, venues, clock, side):
    old = venues.transport.handler
    for row in venues.products:
        venues.quotes[row["instId"]] = {"bidSz" if side > 0 else "askSz": "1"}

    def send(req):
        if req.url.path.endswith("/market/books"):
            return response(
                [
                    {
                        "asks": [["100.01", "10" if side > 0 else "1", "0", "1"]],
                        "bids": [["99.99", "1" if side > 0 else "10", "0", "1"]],
                        "ts": str(clock[0]),
                    }
                ]
            )
        return old(req)

    venues.transport.handler = send
    book = host.tick(0, side=side, vol=300)
    assert book and all(v > 200 for v in host.run.orders.frozen_plan.values())
    assert all(D(leg["holding"]["net"]) == side for leg in book.values())
