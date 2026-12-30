"""只走固定模拟适配器和内存盘口，不连接外部服务。"""

from contextlib import closing
from decimal import Decimal as D
from threading import Event

import pytest
import test_demo_portfolio as fixture

from autosali.demo_experiment_risk import LEVELS, QUOTE_MS, _quote, proposal
from autosali.models import Instrument, Side
from autosali.okx.account import Funds
from autosali.okx.demo import DemoError
from autosali.risk.portfolio import Exposure
from autosali.settings import Rejected

exchange, clock, market, venues = fixture.exchange, fixture.clock, fixture.market, fixture.venues
BTC, SOL = fixture.BTC, fixture.SOL
PRODUCT = Instrument(BTC, D(".01"), D(".01"), D(".01"), D(".01"), D(100), 100)


def level(price, quantity):
    return [price, quantity, "0", "1"]


def book(at):
    # 100.01 的买单最高 100.06，99.99 的卖单最低 99.95。
    return {
        "ts": str(at),
        "asks": [
            level("100.01", "0.01"),
            level("100.05", "1.50"),
            level("100.06", "2.00"),
            level("100.07", "30"),
            level("100.21", "999"),
        ],
        "bids": [
            level("99.99", "9.15"),
            level("99.97", "8"),
            level("99.95", "6"),
            level("99.94", "4"),
            level("99.79", "999"),
        ],
    }


def inject(venues, order_book, symbol=BTC, size=LEVELS, environment="1"):
    original = venues.transport.handler

    def local(req):
        if not req.url.path.endswith("/market/books"):
            return original(req)
        assert req.url.host == "openapi.okx.com" and req.method == "GET"
        assert req.headers.get_list("x-simulated-trading") == ["1"]
        assert not any(k.startswith("ok-access") for k in req.headers)
        assert dict(req.url.params) == {"instId": symbol, "sz": str(size)}
        result = fixture.response([order_book])
        result.headers["x-simulated-trading"] = environment
        return result

    venues.transport.handler = local


@pytest.mark.parametrize(
    "symbol,side,equity,target,qty,price,depth,other",
    [
        (BTC, "buy", "259", "2.58", "2.58", "100.06", "3.51", "27.15"),
        (SOL, "sell", "2134", "21.34", "21.34", "99.95", "23.15", "33.51"),
        (BTC, "buy", "5000", "49.97", "3.51", "100.06", "3.51", "27.15"),
        (SOL, "sell", "5000", "50.00", "23.15", "99.95", "23.15", "33.51"),
    ],
)
def test_3m_directional_ladder_ioc_and_budget(
    venues, clock, symbol, side, equity, target, qty, price, depth, other
):
    inject(venues, book(clock[0]), symbol)
    for row in venues.products:
        row.update(minSz="0.01", lotSz="0.01")
    with venues.api() as api:
        api.verify()
        sizing = {}
        funds = Funds(D(equity), D(equity) * D(".90"), clock[0])
        order, timestamp = proposal(
            api._reader,
            funds,
            side,
            clock[0],
            symbol=symbol,
            reference=D(100),
            target_percent=5,
            slots=5,
            sizing=sizing,
        )
        assert timestamp == clock[0] and order.price == D(price)
        assert order.ioc and not order.reduce_only and order.leverage == 2
        assert order.quantity == D(qty) and order.filled == 0
        assert D(sizing["targetQty"]) == D(target) and D(sizing["plannedQty"]) == D(qty)
        if qty == "3.51":
            assert D(sizing["entrySlipBps"]) > D(5)
            assert D(sizing["entryVwap"]) > D("100.05")
        caps = sizing["sizeCaps"]
        assert set(caps) == {
            "depth",
            "exitDepth",
            "tier",
            "exchange",
            "margin",
            "risk",
            "budget",
            "exposure",
            "available",
        }
        assert D(caps["depth"]) == D(depth) and D(caps["exitDepth"]) == D(other)
        assert min(map(D, caps.values())) == D(qty)
        assert order.quantity % D(".01") == 0
        assert order.reservation.notional * 5 <= funds.equity * D(".05")
        assert not venues.posts


@pytest.mark.parametrize("reason", ["exitDepth", "risk"])
def test_reverse_and_risk_independently_bind(venues, clock, reason):
    order_book = book(clock[0])
    if reason == "exitDepth":
        order_book["bids"] = [level("99.99", "0.01"), level("99.85", "1.20"), level("99.79", "30")]
    inject(venues, order_book)
    venues.products[0].update(minSz="0.01", lotSz="0.01")
    with venues.api() as api:
        api.verify()
        held = Exposure(normal=D("124.98")) if reason == "risk" else Exposure()
        sizing = {}
        order, _ = proposal(
            api._reader,
            Funds(D(5000), D(4500), clock[0]),
            "buy",
            clock[0],
            reference=D(100),
            target_percent=5,
            slots=5,
            other=held,
            sizing=sizing,
        )
        assert sizing["sizeReason"] == reason
        assert D(sizing["sizeCaps"][reason]) == order.quantity < D("3.51")
        if reason == "exitDepth":
            assert order.quantity == D("1.21")
        else:
            assert order.reservation.normal + held.normal <= D(125)
        assert not venues.posts


@pytest.mark.parametrize(
    "fault",
    [
        "crossed",
        "wide",
        "tick",
        "lot",
        "time",
        "future",
        "foreign",
        "wrong",
        "count",
        "long",
        "empty",
        "reverse",
        "duplicate",
        "negative",
        "environment",
    ],
)
def test_invalid_depth_refused(venues, clock, fault):
    b = book(clock[0])
    if fault == "crossed":
        b["bids"][0][0] = "100.01"
    if fault == "wide":
        b["bids"] = [level("99.90", "9")]
    if fault == "tick":
        b["asks"][1][0] = "100.025"
    if fault == "lot":
        b["asks"][1][1] = "0.001"
    if fault == "time":
        b["ts"] = str(clock[0] - QUOTE_MS)
    if fault == "future":
        b["ts"] = str(clock[0] + 1)
    if fault == "foreign":
        b["instId"] = SOL
    if fault == "wrong":
        b["instType"] = "SPOT"
    if fault == "count":
        b["asks"][0][3] = "0"
    if fault == "long":
        b["asks"] *= LEVELS
    if fault == "empty":
        b["bids"] = []
    if fault == "reverse":
        b["asks"][2][0] = "100.03"
    if fault == "duplicate":
        b["bids"][2][0] = "99.97"
    if fault == "negative":
        b["bids"][-1][1] = "-1"
    inject(venues, b, environment="0" if fault == "environment" else "1")
    with venues.api() as api:
        api.verify()
        with pytest.raises((Rejected, DemoError)):
            _quote(api._reader, PRODUCT, Side.LONG)
        assert not venues.posts


@pytest.mark.parametrize(
    "direction,edge,qty",
    [(Side.LONG, "100.01", "3.51"), (Side.SHORT, "99.99", "23.15")],
)
def test_exit_review_uses_only_reducing_side(venues, clock, direction, edge, qty):
    inject(venues, book(clock[0]))
    with venues.api() as api:
        api.verify()
        mark, top, stamp, depth, spread = _quote(api._reader, PRODUCT, direction)
        assert (mark, top, stamp, depth, spread) == (D(100), D(edge), clock[0], D(qty), D(2))
        assert not venues.posts


def test_daily_keeps_minimum_and_single_level(venues, clock):
    b = book(clock[0])
    b["asks"] = [level("100.01", "10")]
    b["bids"] = [level("99.99", "9")]
    inject(venues, b, size=1)
    with venues.api() as api:
        api.verify()
        order, _ = proposal(api._reader, Funds(D(5000), D(4500), clock[0]), "buy", clock[0])
        assert order.price == D("100.06") and order.quantity == D(2) and not venues.posts


@pytest.mark.postgres
def test_multiple_level_partial_ioc_keeps_only_fill_and_does_not_retry(
    pg_db, venues, clock, tmp_path
):
    venues.products = venues.products[:1]
    venues.partial = True
    inject(
        venues,
        {
            "ts": str(clock[0]),
            "asks": [
                level("100.01", "2"),
                level("100.02", "5"),
                level("100.06", "3"),
                level("100.07", "30"),
            ],
            "bids": [level("99.99", "2"), level("99.93", "20")],
        },
    )
    with closing(fixture.DemoSession(pg_db[0], fixture.KEYS, home=tmp_path)) as s:
        s.connect()
        s.three_minute(Event(), target_percent=10)
        for _ in range(4):
            live = s.tick()
        assert len(venues.posts) == 1
        _, order = venues.posts[0]
        assert order["ordType"] == "ioc" and order["sz"] == "10" and order["px"] == "100.06"
        item = live["portfolio"]["items"][0]
        assert item["quantity"] == "10" and item["filled"] == "1" and item["covered"]
        assert item["sizeReason"] == "depth"
        assert venues.protection[BTC]["sz"] == "1"
        assert s.finish()["state"] == "finishing"
        clock[0] += fixture.three.STEP
        for _ in range(4):
            if s.tick()["state"] == "ended":
                break
        assert len(venues.posts) == 2 and not venues.positions
        exit_order = venues.posts[-1][1]
        assert exit_order["reduceOnly"] and exit_order["side"] == "sell" and exit_order["sz"] == "1"


def test_weighted_depth():
    from autosali.demo_experiment_risk import _weighted_price

    levels = [(D("100.01"), D(1)), (D("100.06"), D(99))]
    assert _weighted_price(levels, D(1)) == D("100.01")
    assert _weighted_price(levels, D(2)) == D("100.035")
    assert (_weighted_price(levels, D(100)) - 100) * 100 == D("5.95")
    with pytest.raises(Rejected, match="深度不足"):
        _weighted_price(levels, D(101))
