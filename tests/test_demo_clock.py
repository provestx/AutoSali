"""只读校时与签名边界，完全离线。"""

import httpx
import pytest
import test_demo_api as fixtures
from test_demo_api import response

from autosali.okx import demo, demo_clock
from autosali.okx.wire import iso_utc

exchange = fixtures.exchange
BASE = 1_798_441_200_000


@pytest.fixture
def source(monkeypatch):
    ticks = [0]
    wall_change = [0]
    monkeypatch.setattr(demo_clock, "ticks", lambda: ticks[0])
    monkeypatch.setattr(demo, "now_ms", lambda: BASE + ticks[0] + wall_change[0])
    return ticks, wall_change


@pytest.mark.parametrize("offset", [4097, -4276])
def test_low_rtt_majority_and_signed_get(exchange, source, offset):
    ticks, change = source
    # 最快的第一个样本是离群值。另两个相符，选其中往返较小者。
    points = iter([(8, offset + 2300), (232, offset + 9), (202, offset)])

    def sample(req):
        assert req.headers["cache-control"] == "no-cache"
        assert not any(k.startswith("ok-access") for k in req.headers)
        delay, delta = next(points)
        ticks[0] += delay
        return response([{"ts": str(BASE + ticks[0] - delay // 2 + delta)}])

    exchange.data["public/time"] = sample
    original = exchange.transport.handler

    def check(req):
        if "ok-access-key" in req.headers:
            assert req.headers["ok-access-timestamp"] == iso_utc(BASE + ticks[0] + offset)
        return original(req)

    exchange.transport.handler = check
    with exchange.api() as api:
        assert api.verify()["at_ms"] == BASE + ticks[0] + offset
        anchor = api._reader.clock.anchor
        assert (anchor.rtt, anchor.offset, anchor.uncertainty) == (202, offset, 102)
        change[0] += 100
        ticks[0] += 500
        assert api.balance()["observedAt"] == BASE + ticks[0] + offset
        assert not exchange.posts


@pytest.mark.parametrize("jump", [8000, -8000])
def test_wall_jump_blocks_signing_until_resampled(exchange, source, jump):
    ticks, change = source
    exchange.data["public/time"] = lambda _: response([{"ts": str(BASE + ticks[0] + 4276)}])
    with exchange.api() as api:
        api.start()
        ticks[0] += 2000
        change[0] += jump
        with pytest.raises(demo.DemoError) as failure:
            api.account_clock()
        assert failure.value.diagnostic == "clock_jump"
        assert api.balance()["observedAt"] == BASE + ticks[0] + 4276
        assert exchange.paths.count("public/time") == 6
        ticks[0] += 61000
        with pytest.raises(demo.DemoError) as failure:
            api.account_clock()
        assert failure.value.diagnostic == "clock_expired"
        assert api.balance()["observedAt"] == BASE + ticks[0] + 4276
        assert exchange.paths.count("public/time") == 9 and not exchange.posts


@pytest.mark.parametrize(
    "reason", ["clock_consensus", "clock_jump", "clock_window", "clock_rtt", "timeout"]
)
def test_bad_time_has_no_private_request(exchange, source, reason):
    ticks, change = source

    def read(_):
        if reason == "timeout":
            raise httpx.ReadTimeout("fixture")
        if reason == "clock_jump":
            change[0] -= 1300
        ticks[0] += 2200 if reason == "clock_rtt" else 50
        delta = 31000 if reason == "clock_window" else ticks[0] * 30
        return response([{"ts": str(BASE + ticks[0] + delta)}])

    exchange.data["public/time"] = read
    with exchange.api() as api, pytest.raises(demo.DemoError) as error:
        api.start()
    assert (error.value.diagnostic or error.value.kind) == reason
    assert 1 <= len(exchange.paths) <= 3 and set(exchange.paths) == {"public/time"}
    assert not exchange.posts


def test_cached_server_time_never_signs(exchange, source):
    ticks, _ = source

    def same(_):
        ticks[0] += 200
        return response([{"ts": str(BASE + 4200)}])

    exchange.data["public/time"] = same
    with exchange.api() as api, pytest.raises(demo.DemoError) as error:
        api.verify()
    assert error.value.diagnostic == "clock_consensus"
    assert exchange.paths == ["public/time"] * 3


def test_actual_anchor_age_before_positions(exchange, source):
    ticks, _ = source
    exchange.data["public/time"] = lambda _: response([{"ts": str(BASE + ticks[0])}])
    with exchange.api() as api:
        api.verify()
        ticks[0] = 39000
        api._sync_clock()
        assert api._reader.clock.anchor.midpoint == 0
        ticks[0] = 59990

        def reply(_):
            ticks[0] = 60094
            return response([])

        exchange.data["account/positions"] = reply
        assert api.positions() == []
        assert api._reader.clock.anchor.midpoint == 59990
        assert exchange.paths[-5:] == ["public/time"] * 3 + ["account/config", "account/positions"]
        assert not exchange.posts


@pytest.mark.parametrize("mode", ["success", "repeated", "identity"])
def test_discard_expired_position_response_and_read_once(exchange, source, mode):
    ticks, _ = source
    exchange.data["public/time"] = lambda _: response([{"ts": str(BASE + ticks[0])}])
    calls = []

    def reply(_):
        calls.append(ticks[0])
        if len(calls) == 1 or mode == "repeated":
            ticks[0] += 60094
        if mode == "identity":
            exchange.data["account/config"] = [dict(fixtures.CONFIG, uid="345")]
        return response([] if len(calls) == 1 else [fixtures.POSITION])

    with exchange.api() as api:
        api.verify()
        exchange.data["account/positions"] = reply
        if mode == "success":
            assert len(api.positions()) == 1
        else:
            with pytest.raises(demo.DemoError) as failure:
                api.positions()
            if mode == "identity":
                assert failure.value.kind == "account"
            else:
                assert failure.value.diagnostic == "clock_expired"
                assert failure.value.clock_values["faultSampleAgeMs"] == 60094
        assert len(calls) == (1 if mode == "identity" else 2)
        assert not exchange.posts
