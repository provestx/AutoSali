"""真实组合入口 + 独立 PG + 内存交易所。绝不联网。"""

from contextlib import closing
from threading import Event

import pytest
import test_demo_portfolio as fixture
from test_demo_api import KEYS, response

from autosali.demo_session import DemoSession

clock, exchange, market, venues = fixture.clock, fixture.exchange, fixture.market, fixture.venues
BTC = fixture.BTC

pytestmark = pytest.mark.postgres


@pytest.mark.parametrize("source", ["dual", "history", "fills", "incomplete", "conflict"])
def test_pending_exposure_protection(pg_db, venues, clock, tmp_path, source):
    venues.products = venues.products[:1]
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.three_minute(Event())
        key, order = next(iter(venues.orders.items()))
        oid = order["ordId"]
        venues.protection.clear()
        venues.positions[BTC]["markPx"] = "96"
        original = venues.data["trade/order"]

        def read(req):
            if (
                req.url.params.get("clOrdId") != key
                or source == "fills"
                or (source == "dual" and "ordId" in req.url.params)
            ):
                return original(req)
            return response([], code="51603")

        venues.data["trade/order"] = read
        venues.data["trade/orders-history"] = (
            []
            if source == "incomplete"
            else [dict(order, cTime=str(clock[0]), clOrdId="bad" if source == "conflict" else key)]
        )
        if source == "fills":
            venues.data["trade/fills"] = lambda req: response(
                [] if "ordId" in req.url.params else [venues.executions[oid]]
            )
        clock[0] += 1000
        view = s.tick()
        if source in ("incomplete", "conflict"):
            for step in (3, 90, 600):
                clock[0] += step * 1000
                view = s.tick()
                assert len(venues.posts) == 1 and view["pending"]
                assert (
                    view["protectionAlerts"][BTC]
                    and view["portfolio"]["items"][0]["protectionAlert"]
                )
                assert s._state["book"][BTC]["pending"]["body"]["clOrdId"] == key
            venues.data["trade/order"] = original
            view = s.tick()
        assert len(venues.posts) == 2, view.get("experimentStatus")
        close = venues.posts[-1][1]
        assert close["reduceOnly"] and close["sz"] == order["sz"] and close["clOrdId"] != key
        venues.data["trade/fills"] = lambda req: response(
            [venues.executions[req.url.params["ordId"]]]
        )
        assert s.finish(immediate=True)["state"] == "ended"
        assert len(venues.posts) == 2


@pytest.mark.parametrize("immediate", [True, False])
@pytest.mark.parametrize("progress", [True, False])
def test_residual_exit(pg_db, venues, clock, tmp_path, immediate, progress):
    venues.products = venues.products[:1]
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.three_minute(Event())
        s.tick()
        position = venues.positions[BTC].copy()
        assert position["pos"] == "2"
        stop = venues.protection[BTC].copy()
        if immediate:
            s.finish(immediate=True)
        else:
            venues.protection.clear()
            s.tick()
        key = venues.posts[-1][1]["clOrdId"]
        exit_row = venues.orders[key]
        oid = exit_row["ordId"]
        exit_row.update(state="canceled", accFillSz="1" if progress else "0")
        if progress:
            venues.executions[oid].update(fillSz="1")
        else:
            read = venues.data["trade/fills"]
            venues.data["trade/fills"] = lambda req: (
                response([]) if req.url.params.get("ordId") == oid else read(req)
            )
        venues.positions[BTC] = dict(position, pos="1" if progress else "2")
        if not progress:
            venues.protection[BTC] = stop
        clock[0] += 1000
        s.tick()
        if not progress:
            for _ in range(3):
                assert s.tick()["reviewRequired"] and len(venues.posts) == 2
            s.pause()
            s.three_minute(Event(), fast_finish=True)
        assert len(venues.posts) == 3
        close = venues.posts[-1][1]
        assert close["reduceOnly"] and close["sz"] == ("1" if progress else "2")
        assert close["clOrdId"] != key
        final = s.tick() if immediate or not progress else s.finish(immediate=True)
        assert final["state"] == "ended" and not venues.positions
        assert len(venues.posts) == 3


@pytest.mark.parametrize("conflict", [True, False])
def test_late_receipt_releases_only_matching_hold(pg_db, venues, clock, tmp_path, conflict):
    import httpx

    venues.products = venues.products[:1]
    submit = venues.post

    def delayed(req):
        submit(req)
        venues.hide.add(BTC)
        raise httpx.ReadTimeout("fixture")

    venues.post = delayed
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        view = s.three_minute(Event())
        assert view["reviewRequired"] and view["unknownCount"] == 1
        assert s.tick()["pending"]
        if conflict:
            s._leg_issue(BTC, "独立冲突须人工核实。")
        venues.hide.clear()
        clock[0] += 1000
        view = s.tick()
        assert not view["pending"] and view["unknownCount"] == 0
        assert not s._binding.api._unknown
        assert view["reviewRequired"] is conflict
        assert len(venues.posts) == 1


def test_local_exclusive_writer(monkeypatch, tmp_path):
    from autosali import demo_writer

    monkeypatch.setattr(demo_writer, "_directory", lambda: tmp_path / "owners")
    account = "1" * 64
    with demo_writer.reserve(account), demo_writer.reserve("2" * 64):
        monkeypatch.setenv("AUTOSALI_HOME", str(tmp_path / "other"))
        with (
            pytest.raises(demo_writer.Rejected, match="本机其他后台"),
            demo_writer.reserve(account),
        ):
            pytest.fail("获得重复授权")
    with demo_writer.reserve(account):
        pass


def test_lost_submit_and_missing_stop_requires_history(pg_db, venues, clock, tmp_path):
    import httpx

    venues.products = venues.products[:1]
    submit = venues.post

    def timeout(req):
        submit(req)
        venues.hide.add(BTC)
        raise httpx.ReadTimeout("fixture")

    venues.post = timeout
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.three_minute(Event())
        key, order = next(iter(venues.orders.items()))
        venues.protection.clear()
        venues.data["trade/orders-history"] = []
        venues.post = submit
        assert s.tick()["protectionAlerts"][BTC] and len(venues.posts) == 1
        venues.data["trade/orders-history"] = [dict(order, cTime=str(clock[0]))]
        clock[0] += 1000
        s.tick()
        assert len(venues.posts) == 2
        body = venues.posts[-1][1]
        assert body["reduceOnly"] and body["clOrdId"] != key
        venues.hide.clear()
        assert s.finish(immediate=True)["state"] == "ended"


@pytest.mark.parametrize("rejected", [False, True])
def test_external_multiple_legs(pg_db, venues, clock, tmp_path, rejected):
    import json

    import httpx

    venues.products = venues.products[:2]
    with closing(DemoSession(pg_db[0], KEYS, home=tmp_path)) as s:
        s.connect()
        s.three_minute(Event())
        s.tick()
        assert not s.tick()["pending"]
        assert len(venues.positions) == 2
        venues.hide.update(venues.positions)
        orders = {}
        fills = {}

        def fail(req):
            body = json.loads(req.content)
            assert body["reduceOnly"]
            sym = body["instId"]
            if rejected and sym == BTC:
                return response([{"clOrdId": body["clOrdId"], "sCode": "51008"}], code="1")
            raise httpx.ReadTimeout("fixture")

        venues.post = fail
        clock[0] += 500
        s.finish(immediate=True)
        s.pause()
        clock[0] += 110000
        posted = len(venues.posts)
        assert posted == 4
        for i, (sym, leg) in enumerate(sorted(s._state["book"].items())):
            p = leg.get("pending") or leg["rejectedExit"]
            body = p["body"]
            oid = str(701 + i)
            orders[sym] = dict(
                body,
                clOrdId="",
                instType="SWAP",
                ordId=oid,
                state="filled",
                category="normal",
                reduceOnly="true",
                accFillSz=body["sz"],
                cTime=str(clock[0] - 2000),
                uTime=str(clock[0] - 1000),
            )
            fills[sym] = {
                "instId": sym,
                "instType": "SWAP",
                "posSide": "net",
                "ordId": oid,
                "tradeId": str(901 + i),
                "billId": str(801 + i),
                "clOrdId": "",
                "subType": "6" if body["side"] == "buy" else "5",
                "side": body["side"],
                "fillSz": body["sz"],
                "fillPx": "99",
                "fee": "-0.001",
                "feeCcy": "USDT",
                "fillTime": orders[sym]["uTime"],
            }
        venues.positions.clear()
        venues.protection.clear()
        venues.data["trade/orders-history"] = lambda r: response([orders[r.url.params["instId"]]])
        venues.data["trade/fills"] = lambda r: response([fills[r.url.params["instId"]]])
        view = s.tick()
        assert view.get("canRetire"), view.get("experimentStatus")
        fee = fills[BTC]["fee"]
        fills[BTC]["fillSz"] = "0.02"
        assert s.retire(confirmed=True)["state"] == "finishing"
        fills[BTC].update(fillSz=orders[BTC]["sz"], fee=fee)
        assert s.retire(confirmed=True)["state"] == "ended"
        assert len(s._state["externalClose"]["legs"]) == 2 and len(venues.posts) == posted
