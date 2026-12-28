"""只用独立 PostgreSQL 和虚拟适配器，走管理服务使用的 DemoSession 入口。"""

import json
from contextlib import closing
from dataclasses import replace
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from autosali import demo_session as runtime
from autosali.demo_session import DemoSession
from autosali.demo_session_signal import Decision, Forecast, Proposal, forecast
from autosali.ledger.types import Entry
from autosali.market import DAY, HOUR
from autosali.models import Instrument, Side
from autosali.risk.portfolio import StudyLimits, Terms
from autosali.settings import Rejected
from autosali.store import database

pytestmark = pytest.mark.postgres
AT = 20_000 * DAY
BTC = "BTC-USDT-SWAP"
SECRET = "raw-response-not-for-storage"


def sample(side=Side.LONG):
    rows = [
        [str(AT - i * HOUR), "100", "100", "100", "100", "1", "1", "1", "1"]
        for i in range(26, 1, -1)
    ]
    weights = {
        "clip": 6,
        "intercept": int(side),
        "weights": [0] * 6,
        "center": [0] * 6,
        "scale": [1] * 6,
    }
    signal = forecast(weights, BTC, AT, rows)
    side = Side.LONG if signal.probability_up > 0.5 else Side.SHORT
    instrument = Instrument(BTC, D(".01"), D(1), D(1), D(".1"), D(10), 1)
    terms = Terms(D(10000), D(10000), D(100), D(".001"), D(".1"), D(1), {2: D(100 - side * 45)})
    entry = Entry(
        instrument, side, 1, AT, D(100), D(100), D(100 - side * 2), D(100 - side * 4), terms
    )
    limits = StudyLimits("A", D(".3"), D(".02"), 0, 1000)
    return Decision(signal, "独立测试信号", Proposal(entry, limits, AT))


class Refused(Rejected):
    unknown = False
    kind = "rejected"


class MissingOrder(Rejected):
    kind = "not_found"


class Halt(BaseException):
    """模拟在远端已经受理、客户端尚未写回时进程退出。"""


class Exchange:
    def __init__(self):
        self.calls = []
        self.orders = {}
        self.placed = []
        self.canceled = []
        self.trades = []
        self.net = D(0)
        self.mark = D(100)
        self.protection = []
        self.clock = AT + 500
        self.error = None
        self.not_found = False
        self.on_place = None
        self.observation = sample()
        self.verify_result = {
            "source": "fixture",
            "environment": "demo",
            "verified": True,
            "trade_permission": True,
        }

    def verify(self):
        self.calls.append("verify")
        return {**self.verify_result, "at_ms": self.clock}

    def start(self):
        self.calls.append("start")
        return self.verify()

    def pause(self):
        self.calls.append("pause")

    def balance(self):
        self.calls.append("balance")
        details = {"ccy": "USDT", "eq": "10000", "availBal": "10000", "uTime": str(self.clock)}
        return {"details": [details], "ignored": SECRET}

    def positions(self):
        self.calls.append("positions")
        if not self.net:
            return []
        return [
            {
                "instId": BTC,
                "instType": "SWAP",
                "posSide": "net",
                "mgnMode": "isolated",
                "pos": str(self.net),
                "avgPx": "100",
                "markPx": str(self.mark),
                "upl": "-0.16",
                "uTime": str(self.clock),
                "ignored": SECRET,
            }
        ]

    def stops(self):
        self.calls.append("stops")
        return self.protection

    def open_orders(self):
        self.calls.append("open_orders")
        return [
            item for item in self.orders.values() if item["state"] in ("live", "partially_filled")
        ]

    def place(self, body):
        self.calls.append("place")
        self.placed.append(body)
        if self.on_place:
            self.on_place(body)
        if self.error == Refused:
            raise Refused(SECRET)
        oid = str(70 + len(self.placed))
        key = body["clOrdId"]
        self.orders[key] = {
            **body,
            "ordId": oid,
            "instType": "SWAP",
            "state": "live",
            "reduceOnly": str(body["reduceOnly"]).lower(),
            "accFillSz": "0",
            "uTime": str(self.clock),
            "ignored": SECRET,
        }
        if self.error:
            raise self.error(SECRET)
        return {"clOrdId": key, "ordId": oid, "sCode": "0", "ignored": SECRET}

    def order(self, symbol, client_id):
        self.calls.append("order")
        assert symbol == BTC
        if self.not_found:
            raise MissingOrder(SECRET)
        return self.orders[client_id]

    def fills(self, symbol, order_id=None):
        self.calls.append("fills")
        assert symbol == BTC
        return [row for row in self.trades if order_id is None or row["ordId"] == order_id]

    def cancel(self, symbol, client_id):
        self.calls.append("cancel")
        self.canceled.append(client_id)
        return {"clOrdId": client_id, "ordId": self.orders[client_id]["ordId"], "sCode": "0"}

    def fill(self, quantity, state, *, stop=True):
        body = self.placed[-1]
        key = body["clOrdId"]
        order = self.orders[key]
        sign = 1 if body["side"] == "buy" else -1
        self.net += sign * D(quantity)
        if quantity:
            self.trades.append(
                {
                    "clOrdId": key,
                    "instType": "SWAP",
                    "instId": BTC,
                    "ordId": order["ordId"],
                    "tradeId": str(len(self.trades) + 1),
                    "fillTime": str(self.clock),
                    "fillPx": "100",
                    "fillSz": str(quantity),
                    "side": body["side"],
                    "posSide": "net",
                    "feeCcy": "USDT",
                    "fee": "-0.01",
                    "fillPnl": "-0.04" if body["reduceOnly"] else "0",
                    "ignored": SECRET,
                }
            )
        order.update(
            state=state, accFillSz=str(D(order["accFillSz"]) + quantity), uTime=str(self.clock)
        )
        self.protection = []
        if self.net and stop and not body["reduceOnly"]:
            self.protection = [
                {
                    "instId": BTC,
                    "instType": "SWAP",
                    "posSide": "net",
                    "tdMode": "isolated",
                    "algoId": "881",
                    "algoClOrdId": key,
                    "state": "live",
                    "reduceOnly": "true",
                    "ordType": "conditional",
                    "side": "sell" if self.net > 0 else "buy",
                    "sz": str(abs(self.net)),
                    **body["attachAlgoOrds"][0],
                }
            ]


@pytest.fixture
def setup(pg_db, monkeypatch):
    conn, dsn, schema = pg_db
    api = Exchange()
    binding = runtime._Binding(
        api, "test-only", lambda: api.observation, fixture=True, executor=api
    )
    monkeypatch.setattr(runtime, "_bind", lambda *_: binding)
    monkeypatch.setattr(runtime, "now_ms", lambda: api.clock)
    with closing(DemoSession(conn)) as session:
        yield SimpleNamespace(
            session=session, api=api, conn=conn, dsn=dsn, schema=schema, binding=binding
        )


def records(conn, category="demo_events"):
    return [
        row[0]
        for row in conn.execute(
            "SELECT payload FROM snapshots WHERE category=%s ORDER BY id", (category,)
        )
    ]


def test_no_implicit_start_and_research_scope_never_arms_adapter(setup, monkeypatch):
    session, api = setup.session, setup.api
    required = {
        "source",
        "state",
        "observedAt",
        "lastAccountAt",
        "reason",
        "account",
        "model",
        "decisions",
        "orders",
        "fills",
        "protection",
        "pnl",
    }
    assert required <= session.snapshot().keys()
    assert session.tick()["state"] == "paused"
    for bad in (False, 1, "true"):
        with pytest.raises(Rejected):
            session.start(confirmed=bad)
    with pytest.raises(Rejected):
        session.start(confirmed=True, model="other")
    assert not api.calls
    # 模拟正式模型边界：即使错误地附带了意图，离线模型也没有委托权限。
    monkeypatch.setattr(runtime, "_bind", lambda *_: replace(setup.binding, executor=None))
    result = session.start(confirmed=True)
    assert result["state"] == "blocked"
    assert result["decisions"][0]["result"] == "research_only"
    assert result["decisions"][0]["source"] == "fixture"
    assert "历史研究" in result["reason"]
    assert result["account"]["equity"] == "10000"
    session.tick()
    assert "start" not in api.calls and not api.placed
    assert not session.pause()["pending"]
    with pytest.raises(Rejected):
        session.end()
    assert session.end(confirmed=True)["state"] == "ended"


@pytest.mark.parametrize("side", [Side.LONG, Side.SHORT])
def test_partial_cancel_protection_pause_and_reducing_exit(setup, side):
    api, session = setup.api, setup.session
    api.observation = sample(side)
    with database(setup.dsn, schema=setup.schema) as independent:

        def already_durable(body):
            assert records(independent, "demo_checkpoint")[-1]["state"]["pending"]["body"] == body

        api.on_place = already_durable
        started = session.start(confirmed=True)
        assert started["state"] == "running" and started["source"] == "fixture"
        assert started["orders"][0]["state"] == "accepted" and started["fills"] == []
        assert started["pending"] and not started["hasPosition"]
        assert api.placed[0]["ordType"] == "ioc" and not api.placed[0]["reduceOnly"]
        api.fill(60, "partially_filled")
        partial = session.tick()
        assert partial["orders"][0]["state"] == "partially_filled"
        assert partial["fills"][0]["fillSz"] == "60"
        assert partial["fills"][0]["decisionId"] == started["decisions"][0]["decisionId"]
        saved = records(setup.conn, "demo_checkpoint")[-1]["state"]["pending"]
        assert {trade["source"] for trade in saved["trades"].values()} == {"fixture"}
        assert len(api.canceled) == 1 and partial["pending"]
        api.trades.append(dict(api.trades[0]))
        assert len(session.tick()["fills"]) == 1 and len(api.canceled) == 1
        api.fill(0, "canceled")
        settled = session.tick()
        assert not settled["pending"] and settled["hasPosition"]
        assert settled["protection"]["verified"] and settled["pnl"]["upl"] == "-0.16"
        assert settled["account"]["positions"][0]["pos"] == str(int(side) * 60)
        assert len(api.placed) == 1
        api.mark -= 3 * side
        assert session.tick()["pending"]
        exit_order = api.placed[-1]
        assert exit_order["reduceOnly"] and exit_order["ordType"] == "market"
        assert exit_order["sz"] == "60" and exit_order["side"] != api.placed[0]["side"]
        api.fill(60, "filled")
        done = session.tick()
        assert not done["hasPosition"] and not done["pending"]
        assert done["fills"][0]["fillPnl"] == "-0.04"
        session.pause()
        session.tick()
        session.start(confirmed=True)
        assert len(api.placed) == 2
    events = records(setup.conn)
    assert {event["source"] for event in events} == {"fixture"}
    assert len([event for event in events if event["kind"] == "fill"]) == 2
    assert SECRET not in json.dumps(
        [session.snapshot(), events, records(setup.conn, "demo_checkpoint")]
    )


def test_zero_fill_duplicate_hour_and_pause(setup):
    session, api = setup.session, setup.api
    session.start(confirmed=True)
    api.fill(0, "canceled")
    assert session.tick()["orders"][0]["state"] == "canceled"
    session.tick()
    session.pause()
    session.start(confirmed=True)
    assert len(api.placed) == 1 and not session.snapshot()["fills"]
    session.end(confirmed=True)
    assert session.tick()["state"] == "ended"


@pytest.mark.parametrize("error", [TimeoutError, Halt])
def test_lost_reply_and_crash_reconcile_by_original_id(setup, error):
    api = setup.api
    api.error = error
    with database(setup.dsn, schema=setup.schema) as first:
        first_session = DemoSession(first)
        if error == Halt:
            with pytest.raises(Halt):
                first_session.start(confirmed=True)
        else:
            result = first_session.start(confirmed=True)
            assert result["state"] == "blocked" and result["pending"]
            assert SECRET not in json.dumps(result)
    session = setup.session
    key = api.placed[0]["clOrdId"]
    api.not_found = True
    waiting = session.start(confirmed=True)
    assert waiting["pending"] and waiting["state"] == "blocked"
    assert all(name in api.calls for name in ("order", "fills", "positions", "open_orders"))
    with pytest.raises(Rejected):
        session.end(confirmed=True)
    api.not_found = False
    api.error = None
    api.fill(100, "filled")
    result = session.tick()
    assert result["fills"][0]["clOrdId"] == key and not result["pending"]
    assert result["state"] == "paused" and len(api.placed) == 1


def test_mismatched_account_keeps_reservation_and_no_retry(setup):
    api, session = setup.api, setup.session
    session.start(confirmed=True)
    api.fill(100, "filled")
    api.net = D(99)
    for _ in range(2):
        status = session.tick()
        assert status["state"] == "blocked" and status["pending"]
        assert not status["fills"] and len(api.placed) == 1


def test_rejection_has_no_phantom_position_or_sensitive_diagnostic(setup):
    api, session = setup.api, setup.session
    api.error = Refused
    result = session.start(confirmed=True)
    assert result["orders"][0]["state"] == "rejected"
    assert not result["pending"] and not result["fills"]
    assert SECRET not in json.dumps([result, records(setup.conn)])
    session.start(confirmed=True)
    assert len(api.placed) == 1


def test_missing_stop_only_reduces_confirmed_position_once(setup):
    api, session = setup.api, setup.session
    session.start(confirmed=True)
    api.fill(45, "canceled", stop=False)
    result = session.tick()
    assert result["pending"] and not result["protection"]["verified"]
    assert len(api.placed) == 2 and api.placed[-1]["sz"] == "45" and api.placed[-1]["reduceOnly"]
    api.fill(15, "canceled", stop=False)
    result = session.tick()
    assert result["state"] == "blocked" and result["hasPosition"]
    assert result["account"]["positions"][0]["pos"] == "30"
    session.tick()
    session.start(confirmed=True)
    assert len(api.placed) == 2


@pytest.mark.parametrize("issue", ["stale", "future", "equity", "budget", "foreign", "hold"])
def test_no_order_for_invalid_inputs_or_no_signal(setup, issue):
    api, session = setup.api, setup.session
    d = api.observation
    if issue == "stale":
        api.clock += 5_000
    elif issue == "future":
        d = replace(d, forecast=replace(d.forecast, at_ms=AT + DAY))
    elif issue in ("equity", "budget"):
        entry = d.proposal.entry
        if issue == "equity":
            entry = replace(entry, terms=replace(entry.terms, equity=D(300)))
        else:
            entry = replace(entry, backup=D(-1))
        d = replace(d, proposal=replace(d.proposal, entry=entry))
    elif issue == "foreign":
        api.net = D(2)
    else:
        d = Decision(Forecast(BTC, AT, 0.5, D(100)), "未形成有效信号")
    api.observation = d
    result = session.start(confirmed=True)
    assert not api.placed
    if issue == "hold":
        assert result["decisions"][0]["result"] == "hold"
    else:
        assert result["state"] == "blocked"


def test_recording_observation_fields_and_missing_values(setup):
    session, api = setup.session, setup.api
    api.clock = AT
    start = session.start(confirmed=True)
    event = start["decisions"][0]
    assert event["predictionKind"] == "late"
    assert not event["a13"]["eligible"] and "fixture" in event["a13"]["missingOrIncompatible"]
    assert event["generatedAt"] == AT and event["targetEnd"] == AT + DAY
    assert len(event["inputCloses"]) == 25 and len(event["modelSha256"]) == 64
    assert event["dataSource"] == "fixture" and event["predictionId"]
    assert start["account"]["fundingFee"] is None
    api.fill(100, "filled")
    api.trades[0]["fillPx"] = "99.9"
    api.trades[0]["fillPnl"] = ""
    positions = api.positions()
    positions[0].update(fundingFee="-1.20", fee="-0.02", realizedPnl="3.60")
    api.positions = lambda: positions
    view = session.tick()
    assert view["fills"][0]["fillPnl"] is None
    assert D(view["fills"][0]["slippageBps"]) == -10
    assert view["pnl"]["fees"] == "-0.02" and view["pnl"]["fundingFee"] == "-1.20"
    assert view["pnl"]["realizedPnl"] == "3.60"
    assert view["fills"][0]["decisionId"] == event["decisionId"]


@pytest.mark.parametrize(
    "change",
    [{"environment": "invalid"}, {"source": "okx_demo"}, {"trade_permission": False}],
)
def test_permission_mismatch_cannot_be_overridden_by_start(setup, monkeypatch, change):
    with pytest.raises(Rejected):
        replace(setup.binding, fixture=False)
    setup.api.verify_result.update(change)
    with pytest.raises(Rejected):
        setup.session.start(confirmed=True)
    assert setup.session.snapshot()["state"] == "blocked"
    assert "start" not in setup.api.calls
    assert not setup.api.placed
    monkeypatch.setenv("AUTOSALI_ENV", "invalid")
    with pytest.raises(Rejected):
        setup.session.start(confirmed=True)
    assert not setup.api.placed


def test_pause_during_decision_keeps_prediction_without_submission(setup, monkeypatch):
    def interrupted():
        setup.session.request_pause()
        return setup.api.observation

    monkeypatch.setattr(runtime, "_bind", lambda *_: replace(setup.binding, decision=interrupted))
    view = setup.session.start(confirmed=True)
    assert not setup.api.placed and view["decisions"][0]["result"] == "blocked"
    assert "暂停" in view["decisions"][0]["reason"]
    assert not view["orders"]


def test_lost_lock_refuses_to_query_or_write_until_recovered(setup):
    session, api = setup.session, setup.api
    start = session.start(confirmed=True)
    setup.conn.execute("SELECT pg_advisory_unlock_all()")
    api.fill(0, "canceled")
    with pytest.raises(Rejected, match="执行权"):
        session.tick()
    assert session.snapshot()["state"] == "blocked" and not session.snapshot()["verified"]
    assert session.snapshot()["fault"]["faultKind"] == "control"
    assert "order" not in api.calls and api.calls[-1] == "pause"
    resumed = session.start(confirmed=True)
    assert not resumed["pending"] and len(api.placed) == 1
    assert resumed["orders"][0]["clOrdId"] == start["orders"][0]["clOrdId"]
    assert any(r.get("faultKind") == "control" for r in records(setup.conn))


def test_mixed_receipt_source_or_older_update_never_settles(setup):
    session, api = setup.session, setup.api
    session.start(confirmed=True)
    api.clock += 100
    api.fill(40, "partially_filled")
    assert session.tick()["pending"]
    api.fill(0, "canceled")
    row = api.orders[api.placed[0]["clOrdId"]]
    row["uTime"] = str(api.clock - 1)
    assert session.tick()["pending"]
    row.update(uTime=str(api.clock), source="okx_demo")
    assert session.tick()["pending"]
    row.update(source="fixture")
    assert not session.tick()["pending"] and len(api.placed) == 1
