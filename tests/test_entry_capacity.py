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
