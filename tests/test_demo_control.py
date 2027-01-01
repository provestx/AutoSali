"""连接 Finder 后台的真实套接字，仅使用内存钥匙串、内存传输及独立 PostgreSQL。"""

import asyncio
import json
import stat
from contextlib import asynccontextmanager, closing
from functools import partial
from threading import Event

import pytest
import test_demo_api
from test_demo_api import KEYS, DemoAPI, response
from test_demo_session import Exchange, records

from autosali import demo_session as runtime
from autosali import vault
from autosali.control import demo, server
from autosali.demo_session_journal import Journal
from autosali.okx import demo as adapter
from autosali.store import database

pytestmark = pytest.mark.postgres
exchange, keychain = test_demo_api.exchange, test_demo_api.keychain

CONFIG = {
    "op": "demoConfigure",
    "uid": KEYS.uid,
    "key": KEYS.key,
    "secret": KEYS.secret,
    "passphrase": KEYS.passphrase,
    "confirmed": True,
}


def redacted(data):
    assert all(v not in str(data) for v in (KEYS.key, KEYS.passphrase, KEYS.secret))


@asynccontextmanager
async def socket(pg_db, tmp_path, monkeypatch, managed=True, keys=None):
    _, dsn, schema = pg_db
    monkeypatch.setattr(server, "database", lambda dsn: database(dsn, schema=schema))
    monkeypatch.setenv("AUTOSALI_HOME", str(tmp_path))
    path = tmp_path / "control.sock"
    service = asyncio.create_task(server.serve(dsn, tmp_path, tmp_path, managed=managed, keys=keys))

    async def request(raw=None, **req):
        # 与 Mac Client.swift 的最大响应一致，组合导出可超过 asyncio 默认的 64 KiB。
        reader, writer = await asyncio.open_unix_connection(path, limit=4 * 1024 * 1024)
        try:
            writer.write(raw or json.dumps(req).encode() + b"\n")
            await writer.drain()
            reply = await asyncio.wait_for(reader.readline(), 3)
            redacted(reply)
            return json.loads(reply)
        finally:
            writer.close()
            await writer.wait_closed()

    try:
        async with asyncio.timeout(4):
            while not path.exists():
                if service.done():
                    service.result()
                await asyncio.sleep(0.01)
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        yield request
    finally:
        if managed and not service.done():
            stop = await request(op="stopLocal", confirmed=True)
            if stop["ok"]:
                await asyncio.wait_for(service, 4)
            else:
                assert "后台继续守护" in stop["message"]
                service.cancel()
                await asyncio.gather(service, return_exceptions=True)
        else:
            service.cancel()
            await asyncio.gather(service, return_exceptions=True)
        assert not path.exists()


async def settled(request):
    async with asyncio.timeout(4):
        while True:
            view = (await request(op="snapshot"))["data"]["demo"]
            assert view["orderAccess"] is False and view["environment"] == "demo"
            if view["state"] not in ("starting", "checking", "stopping", "finishing"):
                return view
            await asyncio.sleep(0.01)


async def test_gui_account_faults_are_specific_and_redacted(
    pg_db, monkeypatch, tmp_path, exchange, keychain
):
    monkeypatch.setattr(adapter, "DemoAPI", partial(DemoAPI, transport=exchange.transport))
    marker = "fixture-diagnostic-hidden"
    stable = dict(test_demo_api.DETAIL, eq="765432100", liab="", crossLiab="", isoLiab="")
    idle = {
        "ccy": "BTC",
        "eq": "1.02",
        "availBal": "",
        "cashBal": "1.02",
        "uTime": "",
        "frozenBal": "0",
        "ordFrozen": "0",
        "isoEq": "0",
        "upl": "",
        "isoLiab": "",
        "liab": "",
        "interest": "",
    }
    async with socket(pg_db, tmp_path, monkeypatch) as request:
        view = await settled(request)
        for expected, config, details in [
            ("account_uid", {"uid": "987654321", "mainUid": "987654321"}, [stable]),
            ("account_type", {"type": "5"}, [stable]),
            ("account_mode", {"acctLv": "3"}, [stable]),
            ("position_mode", {"posMode": "long_short_mode"}, [stable]),
            ("auto_loan", {"autoLoan": True}, [stable]),
            ("copy_role", {"roleType": "1"}, [stable]),
            ("permission", {"perm": "read_only,trade,withdraw"}, [stable]),
            ("asset_currency", {}, [stable, stable]),
            ("time_usdt_invalid", {}, [dict(stable, uTime="")]),
            ("asset_debt", {}, [dict(idle, crossLiab="1"), stable]),
            ("asset_busy", {}, [dict(idle, frozenBal="1"), stable]),
            ("asset_unverified", {}, [dict(idle, ordFrozen=""), stable]),
            ("usdt_missing", {}, [idle]),
            ("usdt_equity", {}, [dict(stable, eq="0")]),
            ("usdt_available", {}, [dict(stable, availBal="")]),
        ]:
            exchange.data["account/config"] = [test_demo_api.MAIN | config | {"label": marker}]
            exchange.data["account/balance"] = [
                {"details": details, "uTime": "110", "label": marker}
            ]
            body = dict(
                CONFIG, uid=KEYS.uid if expected == "account_uid" else "", revision=view["revision"]
            )
            assert (await request(**body))["ok"]
            view = await settled(request)
            assert view["kind"] == expected and not view["verified"]
            assert (
                view["account"] is None
                and not view.get("code")
                and not keychain[1].set_password.called
            )
            assert all(private not in str(view) for private in (marker, "765432100", "987654321"))
        exchange.data["account/balance"] = [{"details": [idle, stable], "uTime": "110"}]
        assert (await request(**dict(CONFIG, uid="", revision=view["revision"])))["ok"]
        view = await settled(request)
        assert view["verified"] and view["state"] == "paused" and not view["orderAccess"]
        account = view["account"]
        assert account["available"] == "8400" and account["equity"] == stable["eq"]
        assert account["assetOverview"]["currencies"][-1] == {
            "ccy": "BTC",
            "cashBal": "1.02",
            "eq": "1.02",
            "availBal": None,
            "eqUsd": None,
        }
        assert marker not in str(view) and "BTC" not in str(
            {k: v for k, v in account.items() if k != "assetOverview"}
        )
        assert not exchange.posts


async def test_gui_ordinary_account_auto_uid(pg_db, monkeypatch, tmp_path, exchange, keychain):
    monkeypatch.setattr(adapter, "DemoAPI", partial(DemoAPI, transport=exchange.transport))
    async with socket(pg_db, tmp_path, monkeypatch) as request:
        before = await settled(request)
        body = dict(CONFIG, uid="", revision=before["revision"])
        for key in ("key", "secret", "passphrase"):
            assert not (await request(**(body | {key: ""})))["ok"]
        exchange.data["account/config"] = lambda _: response([], "50101", 401)
        assert (await request(**body))["ok"]
        bad = await settled(request)
        assert (
            bad["code"] == "50101" and not bad["verified"] and not keychain[1].set_password.called
        )
        exchange.data["account/config"] = [test_demo_api.MAIN]
        assert (await request(**(body | {"revision": bad["revision"]})))["ok"]
        view = await settled(request)
        assert view["verified"] and view["state"] == "paused" and not view["orderAccess"]
        assert view["account"]["available"] == "8400"
        assert view["accountReadMs"] >= 0
        assert "后台继续守护" in (await request(op="stopLocal", confirmed=True))["message"]
        assert (
            await request(op="stopForUpdate", confirmed=True, version=server.version("autosali"))
        )["blocked"] == "session" and "uid" not in str(view).lower()
        assert demo.demo_vault.load() == KEYS and not exchange.posts


async def test_configure_observe_pause_end_restart_delete(
    pg_db, monkeypatch, tmp_path, exchange, keychain
):
    conn, _, _ = pg_db
    items, store = keychain
    monkeypatch.setattr(adapter, "DemoAPI", partial(DemoAPI, transport=exchange.transport))
    async with socket(pg_db, tmp_path, monkeypatch) as request:
        before = await settled(request)
        assert before["source"] == "local" and not before["configured"]
        assert (await request(op="demoObserve"))["observation"]["sessions"] == []
        body = dict(CONFIG, revision=before["revision"])
        for extra in ({"env": "live"}, {"confirmed": 1}, {"revision": ""}, {"fixture": False}):
            assert not (await request(**(body | extra)))["ok"]
        assert not (await request(b'{"op":"demoConfigure","op":"snapshot"}\n'))["ok"]
        assert not store.mock_calls and not exchange.paths
        saved = exchange.data["account/config"]
        exchange.data["account/config"] = lambda _: response([], code="50101", msg=KEYS.secret)
        assert (await request(**body))["ok"]
        bad = await settled(request)
        assert bad["code"] == "50101" and not bad["verified"] and not store.mock_calls
        exchange.data["account/config"] = saved
        body["revision"] = bad["revision"]
        assert (await request(**body))["ok"]
        assert not (await request(**body))["ok"]
        view = await settled(request)
        assert view["source"] == "fixture" and view["state"] == "paused"
        assert view["verified"] and not view["canStart"] and view["model"] is None
        assert view["account"]["available"] == "8400"
        sid, rev = view["sessionId"], view["revision"]
        assert not (
            await request(op="demoStart", model=runtime.MODEL, revision=rev, confirmed=True)
        )["ok"]
        assert not (await request(op="demoDelete", revision=rev, confirmed=True))["ok"]
        assert (await request(op="demoPause"))["ok"]
        view = await settled(request)
        result = (await request(op="demoObserve", sessionId=sid))["observation"]
        assert result["sessions"][0]["source"] == "fixture"
        assert result["curve"][-1]["available"] == "8400" and result["decision"] is None
        assert (await request(op="demoEnd", confirmed=True, revision=view["revision"]))["ok"]
        ended = await settled(request)
        assert ended["state"] == "ended" and ended["account"] is None
        assert not exchange.posts
    store.reset_mock()
    exchange.paths.clear()
    async with socket(pg_db, tmp_path, monkeypatch) as request:
        view = await settled(request)
        assert view["configured"] and not view["verified"] and not view["canStart"]
        assert not store.mock_calls and not exchange.paths
        assert (await request(op="demoDelete", confirmed=True, revision=view["revision"]))["ok"]
        assert not (await settled(request))["configured"]
        assert items == {(vault.SERVICE, vault.SLOT): "existing"}
        assert not exchange.paths
    redacted(conn.execute("SELECT payload FROM snapshots").fetchall())
    redacted(conn.execute("SELECT * FROM control_audit").fetchall())


async def test_checkpoint_survives_restart_and_cannot_be_replaced(
    pg_db, monkeypatch, tmp_path, exchange, keychain
):
    # 只注入本机未决标记，不编造交易所回执。
    conn, _, _ = pg_db
    journal = Journal(conn, "1" * 64, fixture=False)
    journal.acquire()
    try:
        journal.record(1, {"pending": {"state": "unknown"}})
    finally:
        journal.release()
    async with socket(pg_db, tmp_path, monkeypatch) as request:
        view = await settled(request)
        assert view["state"] == "blocked" and view["pending"] and not view["verified"]
        assert view["sessionId"] == journal.session_id
        for op in ("demoEnd", "demoDelete", "demoConfigure", "demoStart"):
            data = CONFIG if op == "demoConfigure" else {"op": op, "confirmed": True}
            assert not (await request(**data, revision=view["revision"]))["ok"]
        assert not keychain[1].mock_calls
        assert (await request(op="demoVerify", revision=view["revision"]))["ok"]
        after = await settled(request)
        assert after["pending"] and after["sessionId"] == journal.session_id
        assert not exchange.paths


@pytest.mark.parametrize("managed", [False, True])
async def test_no_demo_in_unmanaged_or_other_account_mode(
    pg_db, monkeypatch, tmp_path, managed, exchange, keychain
):
    class OtherAccount:
        def __init__(self, keys):
            assert keys is KEYS

        async def run(self):
            await asyncio.Event().wait()

    monkeypatch.setattr(server, "AccountView", OtherAccount)
    async with socket(
        pg_db, tmp_path, monkeypatch, managed=managed, keys=KEYS if managed else None
    ) as request:
        for cmd in (CONFIG, {"op": "demoVerify"}, {"op": "demoObserve"}):
            assert not (await request(**cmd))["ok"]
        assert not keychain[1].mock_calls and not exchange.paths


def test_monitor_separate_from_research_and_pause_sticky(pg_db, monkeypatch):
    conn, _, _ = pg_db
    api = Exchange()
    binding = runtime._Binding(api, "test-only", lambda: api.observation, fixture=True)
    monkeypatch.setattr(runtime, "_bind", lambda *_: binding)
    monkeypatch.setattr(runtime, "now_ms", lambda: api.clock)
    with closing(runtime.DemoSession(conn)) as session:
        view = session.connect()
        assert view["state"] == "paused" and not view["decisions"] and not api.placed
        abort = Event()
        abort.set()
        assert session.research(abort)["state"] == "paused"
        assert not session.tick()["decisions"]
        abort.clear()
        view = session.research(abort)
        assert view["decisions"][0]["result"] == "research_only"
        session.pause()
        api.clock += 5000
        assert session.tick()["lastAccountAt"] == api.clock
        assert session.research(abort)["state"] == "blocked"
        assert len([item for item in records(conn) if item["kind"] == "decision"]) == 1
        assert "start" not in api.calls and not api.placed
        assert session.end(confirmed=True)["state"] == "ended"


async def test_stale_account_hidden(pg_db):
    ctl = demo.DemoController(pg_db[0], None)
    try:
        ctl.view.update(verified=True, account={"source": "fixture"}, lastAccountAt=1)
        view = ctl.snapshot()
        assert not view["verified"] and view["account"] is None and view["kind"] == "timeout"
    finally:
        await ctl.close()


def test_monitor_has_its_own_clock_change_and_finishing_until_flat(pg_db, monkeypatch):
    conn, _, _ = pg_db
    api = Exchange()

    def refuse_model():
        pytest.fail("仅观察不能调用模型")

    binding = runtime._Binding(api, "test-only", refuse_model, fixture=True)
    monkeypatch.setattr(runtime, "_bind", lambda *_: binding)
    monkeypatch.setattr(runtime, "now_ms", lambda: api.clock)
    api.net = 2
    with closing(runtime.DemoSession(conn)) as session:
        before = session.connect()
        assert before["hasPosition"] and not before["canStart"] and before["canObserve"]
        assert before["startedAt"] is None and before["change"] is None
        api.clock += 126
        started = session.research(Event(), include_model=False)
        start = api.clock
        assert started["state"] == "observing" and started["startedAt"] == start
        assert not started["decisions"] and len(started["series"]) == 1
        assert started["change"] is None and started["bills"] is None
        with pytest.raises(runtime.Rejected):
            session.research(Event(), include_model=False)
        api.clock += 1503
        get = api.balance

        def changed():
            row = get()
            row["details"][0]["eq"] = "10012.34"
            return row

        monkeypatch.setattr(api, "balance", changed)
        current = session.tick()
        assert current["change"] == {"amount": "12.34", "percent": "0.123400", "since": start}
        assert current["series"] == [
            {"at": start, "equity": "10000"},
            {"at": api.clock, "equity": "10012.34"},
        ]
        assert current["account"]["positions"][0]["pos"] == "2" and current["bills"] is None
        view = session.finish()
        assert view["state"] == "finishing" and view["hasPosition"]
        assert not view["canObserve"] and not view["canStart"]
        with pytest.raises(runtime.Rejected):
            session.research(Event(), include_model=False)
        assert session.tick()["state"] == "finishing"
        session.close()
        assert records(conn, "demo_checkpoint")[-1]["state"]["finishing"]
        api.clock += 5000
        assert session.connect()["state"] == "finishing"
        api.net = 0
        api.protection = [{"algoId": "19", "ordType": "trigger"}]
        waiting = session.tick()
        assert waiting["state"] == "finishing" and waiting["pending"]
        api.protection = []
        api.clock += 5000
        assert session.tick()["state"] == "ended"
        assert not records(conn, "demo_checkpoint")[-1]["state"]["finishing"]
        assert not api.placed and not api.canceled and "start" not in api.calls
        types = [row["state"] for row in records(conn) if row["kind"] == "session"]
        assert "observing" in types and "finishing" in types and types[-1] == "ended"


async def test_no_early_end_on_external_strategy_order(
    pg_db, monkeypatch, tmp_path, exchange, keychain
):
    from test_demo_api import BTC

    from autosali.okx.account import ALGO_TYPES

    monkeypatch.setattr(adapter, "DemoAPI", partial(DemoAPI, transport=exchange.transport))
    monkeypatch.setattr(demo, "PERIOD", 0.2)
    queried = set()

    def pending(req):
        kind = req.url.params["ordType"]
        queried.add(kind)
        return response(
            [{"algoId": "801", "instId": BTC, "instType": "SWAP", "ordType": "trigger"}]
            if kind == "trigger"
            else []
        )

    exchange.data["trade/orders-algo-pending"] = pending
    async with socket(pg_db, tmp_path, monkeypatch) as request:
        before = await settled(request)
        assert (await request(**CONFIG, revision=before["revision"]))["ok"]
        view = await settled(request)
        assert view["pending"] and view["account"]["stops"] == 1 and queried == set(ALGO_TYPES)
        end = {"op": "demoEnd", "confirmed": True, "revision": view["revision"]}
        assert (await request(**end))["ok"]
        assert not (await request(**end))["ok"]
        async with asyncio.timeout(4):
            while True:
                closing_view = (await request(op="snapshot"))["data"]["demo"]
                if closing_view.get("finishing"):
                    break
                await asyncio.sleep(0.02)
        assert closing_view["state"] == "finishing"
        for op in ("demoDelete", "demoEnd", "demoMonitor"):
            assert not (await request(op=op, confirmed=True, revision=closing_view["revision"]))[
                "ok"
            ]
        exchange.data["trade/orders-algo-pending"] = []
        final = await settled(request)
        assert final["state"] == "ended" and not exchange.posts
        assert (await request(op="demoObserve"))["observation"]["sessions"][0]["status"] == "已结束"


async def test_first_monitor_strategy_install(pg_db, monkeypatch, tmp_path, exchange, keychain):
    """真实窗口套接字、模拟传输及隔离数据库。只在控制器投影中替代来源。"""
    import os
    from uuid import uuid4

    from test_demo_modules import m, setup, t, ui

    mat, strategies, grants = setup()
    lib = m.Library(tmp_path / "modules.sqlite")
    monkeypatch.setattr(ui, "Library", lambda: lib)
    monkeypatch.setattr(ui.flow_install, "installed", lambda **kw: mat)
    monkeypatch.setattr(ui, "now_ms", lambda: t - 1)
    monkeypatch.setattr(m, "discover", lambda: (strategies, grants, ("s", "g")))
    monkeypatch.setattr(adapter, "DemoAPI", partial(DemoAPI, transport=exchange.transport))
    captured = []
    original = server.Control

    def capture(*args, **kw):
        control = original(*args, **kw)
        captured.append(control)
        return control

    monkeypatch.setattr(server, "Control", capture)
    async with socket(pg_db, tmp_path, monkeypatch) as request:
        before = await settled(request)
        assert (await request(**dict(CONFIG, revision=before["revision"])))["ok"]
        view = await settled(request)
        assert view["source"] == "fixture" and view["state"] == "paused" and view["verified"]
        assert view["startedAt"] is None
        control = captured[0]
        control.window = "desktop"
        control.archive = tmp_path / "archive"
        token = uuid4().hex
        (tmp_path / "run").mkdir(exist_ok=True)
        (tmp_path / "run/current-window.json").write_text(
            json.dumps({"instance": control.instance, "pid": os.getpid(), "token": token})
        )
        c = control.demo
        assert not c.can_restart()

        async def choose(action, **kw):
            return await request(
                op="demoModules",
                version="0.2.2",
                manifest=mat.digest,
                action=action,
                _window=token,
                **kw,
            )

        state = (await choose("list"))["modules"]
        key = state["options"][0]["choice"]["module"]
        change = {"confirmed": True, "generation": 0, "key": key}
        assert not (await choose("install", **change))["ok"]
        original_view = dict(c.view, source="okx_demo")
        c.view = original_view
        assert (await choose("list"))["modules"]["selectionIssue"] is None
        result = await choose("install", **change)
        assert result["ok"], result.get("message")
        assert lib.snapshot() == (1, key, None)
        for override, reason in [
            ({"hasPosition": True}, "空仓"),
            ({"account": dict(view["account"], positions=[{}])}, "空仓"),
            ({"account": dict(view["account"], openOrders=1)}, "挂单"),
            ({"account": dict(view["account"], stops=1)}, "保护单"),
            ({"pending": True}, "未决"),
            ({"unknownCount": 1}, "未决"),
            ({"startedAt": 1}, "已启动"),
            ({"verified": False}, "未核实"),
            ({"lastAccountAt": 1}, "过期"),
            ({"reviewRequired": True}, "复核"),
        ]:
            c.view = original_view | override
            reject = await choose("rollback", confirmed=True, generation=1, key="")
            assert not reject["ok"] and reason in reject["message"], reject.get("message")
            assert lib.snapshot() == (1, key, None)
        c.view = original_view
        assert (await choose("list"))["modules"]["generation"] == 1
        assert (await choose("rollback", confirmed=True, generation=1, key=""))["ok"]
        assert lib.snapshot() == (2, None, key)
        assert not c.can_restart() and not exchange.posts

        c.busy = "checking"
        checking = (await choose("list"))["modules"]
        assert checking["options"] and "处理请求" in checking["selectionIssue"]
        assert not (await choose("install", **(change | {"generation": 2})))["ok"]
        c.busy = None
        c.view = dict(original_view, state="ended", startedAt=1, verified=False)
        assert (await choose("list"))["modules"]["selectionIssue"] is None
        assert (await choose("install", **(change | {"generation": 2})))["ok"]
        assert lib.snapshot() == (3, key, None)
        assert not exchange.posts
