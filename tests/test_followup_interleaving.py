"""只使用隔离账本和内存 HTTP。覆盖两个不同原号及排队和传输的分界。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event

import httpx
import pytest
import test_demo_portfolio as fixture
from test_demo_api import KEYS

from autosali.demo_session import DemoSession

clock, exchange, market, venues = fixture.clock, fixture.exchange, fixture.market, fixture.venues
BTC, ETH = fixture.BTC, fixture.ETH
pytestmark = pytest.mark.postgres


@pytest.mark.parametrize("conflict", [False, True])
def test_intermixed_unknown_exit_and_separate_slow_receipt(
    pg_db, venues, clock, tmp_path, conflict
):
    venues.products = venues.products[:2]
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.three_minute(Event())
        s.tick()
        s.tick()
        assert set(venues.positions) == {BTC, ETH}
        venues.protection.clear()
        old = venues.post

        def delayed(req):
            result = old(req)
            if len(venues.posts) == 4:
                venues.hide.update((BTC, ETH))
                raise httpx.ReadTimeout("fixture")
            return result

        venues.post = delayed
        v = s.tick()
        assert v["unknownCount"] == 1 and v["inFlightCount"] == 2 and len(venues.posts) == 4
        assert s.tick()["reviewRequired"]
        if conflict:
            s._leg_issue(ETH, "归属冲突，须独立复核。")
        venues.hide.remove(BTC)
        clock[0] += 500
        v = s.tick()
        assert v["reviewRequired"] and v["inFlightCount"] == 1
        venues.hide.clear()
        clock[0] += 500
        v = s.tick()
        assert v["inFlightCount"] == 0 and not s._binding.api._unknown
        assert v["reviewRequired"] is conflict
        assert len(venues.posts) == 4


@pytest.mark.parametrize("boundary", ["queued", "transport", "timeout"])
def test_pause_at_exit_dispatch(pg_db, venues, clock, tmp_path, monkeypatch, boundary):
    venues.products = venues.products[:1]
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.three_minute(Event())
        s.tick()
        assert len(venues.positions) == len(venues.posts) == 1
        submit = ThreadPoolExecutor.submit
        post = venues.post
        api = s._binding.api
        triggered = Event()

        def schedule(pool, fn, *args, **kwargs):
            if pool._thread_name_prefix == "demo-reduce" and boundary == "queued":
                triggered.set()
                s.request_pause()
            return submit(pool, fn, *args, **kwargs)

        def send(req):
            if boundary != "queued":
                triggered.set()
                s.request_pause()
            reply = post(req)
            if boundary == "timeout":
                raise httpx.ReadTimeout("fixture")
            return reply

        venues.post = send
        monkeypatch.setattr(ThreadPoolExecutor, "submit", schedule)
        s.finish(immediate=True)
        assert triggered.is_set()
        hold = s._state["book"][BTC]
        if boundary == "queued":
            assert len(venues.posts) == 1 and not hold.get("pending")
            assert BTC in venues.positions and not api._unknown and len(api._submitted) == 1
            assert not hold.get("exitBlocked")
        else:
            assert len(venues.posts) == 2
            assert hold["pending"]["state"] == ("unknown" if boundary == "timeout" else "accepted")
            assert hold["pending"]["submittedAt"] == clock[0]
            assert api._unknown is (boundary == "timeout")


def test_account_sample_does_not_move_with_later_work(pg_db, venues, clock, tmp_path):
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        sample = s._read_account()
        at = s.timeline_ms()
        clock[0] += 2400
        s._account(sample)
        v = s.snapshot()
        assert v["lastAccountAt"] == at
        assert v["observedAt"] == at + 2400


def test_pause_between_two_worker_handoffs(pg_db, venues, clock, tmp_path, monkeypatch):
    """第一笔已交给 HTTP 时暂停第二笔，不能互相借用时间、占位或回执。"""
    venues.products = venues.products[:2]
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.three_minute(Event())
        s.tick()
        s.tick()
        assert set(venues.positions) == {BTC, ETH}
        submit = ThreadPoolExecutor.submit
        post = venues.post
        first_started = Event()
        second_queued = Event()
        count = 0

        def schedule(pool, fn, *args, **kwargs):
            nonlocal count
            if pool._thread_name_prefix == "demo-reduce":
                count += 1
                if count == 2:
                    assert first_started.wait(2)
                    s.request_pause()
                    second_queued.set()
            return submit(pool, fn, *args, **kwargs)

        def send(req):
            first_started.set()
            assert second_queued.wait(2)
            return post(req)

        venues.post = send
        monkeypatch.setattr(ThreadPoolExecutor, "submit", schedule)
        s.finish(immediate=True)
        assert count == 2 and len(venues.posts) == 3
        sent = venues.posts[-1][1]
        (other,) = venues.positions
        assert other != sent["instId"]
        first = s._state["book"][sent["instId"]]["pending"]
        assert first["submittedAt"] == clock[0] and first["state"] == "accepted"
        second = s._state["book"][other]
        assert not second.get("pending") and not second.get("exitBlocked")
        assert not s._binding.api._unknown
