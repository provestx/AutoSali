"""只改变拟单后读取的交易所限制，使用真实会话和内存响应。"""

from contextlib import closing
from threading import Event

import pytest
import test_demo_portfolio as fixture
from test_demo_api import KEYS, response

from autosali.demo_session import DemoSession
from autosali.okx.demo import DemoAPI

clock, exchange, market, venues = fixture.clock, fixture.exchange, fixture.market, fixture.venues


@pytest.mark.postgres
@pytest.mark.parametrize("route, cap", [("public", "maxTriggerSz"), ("account", "maxStopSz")])
@pytest.mark.parametrize("ceiling", ["1", "2"])
def test_minimum_rechecks_reduced_exchange_limit(
    pg_db, venues, clock, tmp_path, monkeypatch, route, cap, ceiling
):
    venues.products = venues.products[:1]
    check = DemoAPI._check_entry
    active = False
    reads = []
    handler = venues.transport.handler

    def preflight(api, body, **kw):
        nonlocal active
        assert body["sz"] == "2" and not api._target_percent
        active = True
        try:
            return check(api, body, **kw)
        finally:
            active = False

    def send(req):
        if active and req.url.path.endswith(f"/{route}/instruments"):
            reads.append(req.url.path)
            return response([{**venues.products[0], cap: ceiling}])
        return handler(req)

    monkeypatch.setattr(DemoAPI, "_check_entry", preflight)
    venues.transport.handler = send
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        view = s.three_minute(Event())
        assert reads
        if ceiling == "1":
            assert not venues.posts
            assert not view["pending"] and not s._binding.api._unknown
            assert any(r.get("entryCheck") == "entry_exchange" for r in fixture.records(pg_db[0]))
        else:
            assert len(venues.posts) == 1
