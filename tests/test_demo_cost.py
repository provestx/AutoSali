"""模拟盘持仓决策对称性与不重复扣费。以下均为隔离合成路径。"""

from decimal import Decimal as D

import pytest

from autosali import demo_review as policy
from autosali import demo_scan as scan
from autosali import demo_three_strategy as strategy
from autosali.control import demo_observe, demo_research
from autosali.demo_results import Results, fill_metrics
from autosali.okx.bills import breakdown

BTC = "BTC-USDT-SWAP"
ETH = "ETH-USDT-SWAP"


@pytest.mark.parametrize("side", ["long", "short"])
def test_buffer(side):
    k = 1 if side == "long" else -1
    other = "short" if k == 1 else "long"

    def vote(p, r, signal, streak=0):
        return policy.retain(side, signal, D(".50") + k * D(p), k * D(r), D(5), D(2), D(1), streak)

    assert vote(".005", ".02", side, 2)[1]["weakWindows"] == 0
    for i in range(2):
        result, row = vote("-.008", "-.1", other, i)
        assert result == "renew" and row["weakWindows"] == i + 1
        assert D(row["switchCostBps"]) == 16 and D(row["edgeBps"]) == D(".2")
    assert vote("0", "0", "flat", 2)[0] == "flat"
    assert vote("-.02", "-.01", other)[0] == "reverse"
    assert vote("-.01", "-9", other)[0] == "reverse"
    assert vote("-.01", "-2.01", "flat")[0] == "flat"
    assert D(policy.entry_cost(k * D(16), D(5), D(2), D(1))["edgeAfterCostBps"]) == 0
    assert D(policy.entry_cost(k * D("16.01"), D(5), D(2), D(1))["edgeAfterCostBps"]) == D(".01")


def test_equal_ranking_and_incumbent():
    row = {
        "instId": BTC,
        "side": "short",
        "probabilityUp": ".48",
        "expectedReturnBps": "-10",
        "targetStart": 2,
        "spreadBps": "2",
    }
    assert scan.rank(row) == scan.rank(
        dict(row, side="long", probabilityUp=".52", expectedReturnBps="10")
    )
    book = {
        ETH: {
            "holding": {"net": "1"},
            "holdStart": 2,
            "holdEdge": "5",
            "holdFee": "5",
            "holdSpread": "2",
            "holdSlip": "1",
        }
    }
    policy.compare_seat(row, book)
    assert (
        row["comparedSymbol"] == ETH
        and D(row["edgeAfterCostBps"]) == -11
        and "不足" in row["reason"]
    )
    assert strategy.REVIEW != strategy.COST_REVIEW


def test_signal_path():
    # 每次开或平按 1000 USDT 名义额、5 基点收费。行情按窗口收益给定，与模型预测不同。
    tape = [
        (".56", "20", 3),
        (".50", "0", -1),
        (".56", "20", 4),
        (".499", "-.1", 0),
        (".56", "20", 1),
        (".43", "-30", 0),
    ]

    def run(aware):
        held = False
        weak = orders = gross = 0
        for p, r, move in tape:
            p, r = D(p), D(r)
            target = strategy.direction(p, r)
            if held:
                if aware:
                    state, facts = policy.retain("long", target, p, r, D(5), D(2), D(1), weak)
                    weak = facts.get("weakWindows", 0)
                    keep = state == "renew"
                else:
                    keep = target == "long"
                if not keep:
                    orders += 1
                    held = False
            elif target == "long" and (
                not aware or D(policy.entry_cost(r, D(5), D(2), D(1))["edgeAfterCostBps"]) > 0
            ):
                orders += 1
                held = True
            if held:
                gross += D(move) / 10
        assert not held
        fees = orders * D(".5")
        return orders, fees, gross, gross - fees

    assert run(False) == (6, 3, D(".8"), D("-2.2"))
    assert run(True) == (2, 1, D(".7"), D("-.3"))


@pytest.mark.parametrize(
    "problem",
    ["none", "foreign", "gap", "unknown", "conflict", "unmatched", "duplicate_bill", "funding"],
)
def test_session_symbols(problem):
    ledger = Results("demo")
    start = 1798451000000
    bills = []
    fills = []
    for i, (oid, side, reduce, size, fee, pnl) in enumerate(
        [
            ("1", "sell", False, "1", "-.1", "0"),
            ("1", "sell", False, "2", "-.2", "0"),
            ("2", "buy", True, "3", "-.3", "2"),
            ("3", "buy", False, "2", ".02", "0"),
            ("4", "sell", True, "1", "-.1", "-.3"),
        ],
        1,
    ):
        fee = str(float(fee))
        pnl = str(float(pnl))
        fill = {
            "kind": "fill",
            "instId": BTC,
            "tradeId": str(i),
            "ordId": oid,
            "side": side,
            "fillTime": start + i * 2,
            "fillPx": "100",
            "fillSz": size,
            "fee": fee,
            "feeCcy": "USDT",
            "fillPnl": pnl,
            "reduceOnly": reduce,
            "source": "fixture",
            "sessionId": "demo",
        }
        if problem == "foreign" and i == 1:
            fill["feeCcy"] = "BTC"
        if problem == "unknown" and i == 1:
            fill["fillPnl"] = None
        fills.append(fill)
        bill = {
            "type": "2",
            "subType": "3",
            "instType": "SWAP",
            "billId": str(i),
            "instId": BTC,
            "ts": str(start + i * 2),
            "tradeId": str(i),
            "fee": fee,
            "ccy": "USDT",
        }
        bills.extend([bill, bill])
        ledger.record(fill)
        ledger.record(fill)
    funding = {
        "type": "8",
        "subType": "173",
        "instType": "SWAP",
        "billId": "8",
        "instId": BTC,
        "ts": str(start + 9),
        "pnl": "-0.05",
        "ccy": "USDT",
    }
    bills.extend([funding, funding])
    if problem == "conflict":
        ledger.record(dict(fills[0], fee="-1"))
    if problem == "unmatched":
        bills = bills[2:]
    if problem == "duplicate_bill":
        bills.append(dict(bills[0], billId="9"))
    if problem == "funding":
        funding.pop("instId")

    class Reader:
        def get(self, *args, **kwargs):
            return bills

        def server_ms(self):
            return start + 12

    proof = {"trades": {}, "funding": {}, "bad": set()}
    breakdown(Reader(), start, start + 12, evidence=proof)
    pos = {
        "instId": BTC,
        "pos": "1",
        "fee": "-0.08",
        "fundingFee": "-0.05",
        "upl": "0.1",
        "realizedPnl": "-0.43",
        "markPx": "100",
    }
    account = {"positions": [pos]}
    ledger.reconcile(account, None if problem == "gap" else proof, {BTC: {"face": "1"}})
    assert (
        account["openedLong"] == account["openedShort"] == 1
        and account["closedOrders"] == 2
        and account["fillCount"] == 5
    )
    if problem != "none":
        assert "currentNet" not in pos and "sessionNet" not in account["symbolTotals"][0]
        return
    assert D(pos["currentNet"]) == D("-.33") and D(pos["exitEstimate"]) == D(".05")
    assert D(pos["sessionNet"]) == D("1.07")
    assert D(demo_research.totals(account)[0]["netRealized"]) == D(".97")
    fill = fills[-1]
    fill.update(fill_metrics(fill, "1"))
    assert D(fill["fillNet"]) == D("-.4") and D(fill["actualFeeBps"]) == 10
    assert "本笔净额" in demo_observe._event(1, start + 12, fill)["detail"]
    assert D(fill_metrics(fills[-2], "1")["actualFeeBps"]) == -1


def test_cooling_is_local_and_requires_new_signal():
    state = {"reviewSha256": strategy.TRIAL_REVIEW, "book": {BTC: {"holding": {"net": "-1"}}}}
    t = 1000000
    assert not policy.turnover(state, BTC, state["book"], 1, t)
    state.update(policy.turnover(state, BTC, {}, 1, t))
    state.update(book={})
    assert state["restUntil"] == {BTC: t + policy.REST}
    assert policy.trial_gate(state, 1, BTC, t + 180000, True) == policy.WAIT_SYMBOL
    assert policy.trial_gate(state, 1, ETH, t, True) == policy.WAIT_SEAT
    assert policy.trial_gate(state, 1, ETH, t + 180000, False) == policy.WAIT_COST
    assert policy.trial_gate(state, 1, ETH, t + 180000, True) is None
    assert policy.trial_gate(state, 2, ETH, t + 180000, False) is None
    assert policy.trial_gate(state, 1, BTC, t + 360000, False) is None
    assert policy.turnover(state, ETH, {ETH: {"holding": {"net": "1"}}}, 1, t + 180000) == {
        "closedSeats": [],
        "restUntil": state["restUntil"],
    }
    assert not policy.turnover(state, ETH, {ETH: {"pending": True}}, 1, t + 180000)
    pending = {"closedSeats": [t, t + 180000], "book": {BTC: {"pending": True}}}
    assert policy.trial_gate(pending, 2, ETH, t + 180000, True) == policy.WAIT_SEAT
    assert policy.trial_gate(pending, 2, ETH, t + 240000, True) is None


@pytest.mark.parametrize("side", ["long", "short"])
def test_independent_symbol_reentry(side):
    sign = 1 if side == "long" else -1
    t = 1700000000000
    record = {"at": t + 5000, "end": t + 180000, "expected": str(sign * 20), "key": "exit"}
    entry = {
        "targetStart": t + 180000,
        "generatedAt": t + 180010,
        "side": side,
        "expectedReturnBps": str(sign * 36),
        "switchCostBps": "16",
        "forecastKeySha256": "new",
    }
    assert policy.reentry(record, entry, None) == policy.WAIT_GAIN
    assert D(entry["reentryGainBps"]) == 16
    entry.update(expectedReturnBps=str(sign * 37))
    assert policy.reentry(record, entry, None) == policy.REENTER
    assert policy.reentry(record, dict(entry, reused=True), None) == policy.WAIT_FRESH
    assert policy.reentry(record, dict(entry, forecastKeySha256="exit"), None) == policy.WAIT_FRESH
    assert policy.reentry(record, dict(entry, targetStart=t + 60000), None) == policy.WAIT_FRESH
    assert (
        policy.reentry(record, dict(entry, expectedReturnBps=str(sign * 16)), None)
        == policy.WAIT_NET
    )
    assert policy.reentry({"at": t}, entry, None) == policy.NO_BASE
    adjacent = dict(
        entry,
        targetStart=t + 360000,
        generatedAt=t + 360001,
        forecastKeySha256="next",
        expectedReturnBps=str(sign * 21),
    )
    prior = dict(entry, targetEnd=t + 360000)
    assert policy.reentry(record, adjacent, prior) == policy.CONFIRMED
    for bad in (
        {"targetEnd": t + 300000},
        {"side": "flat"},
        {"expectedReturnBps": str(sign * 16)},
        {"forecastKeySha256": "next"},
    ):
        assert policy.reentry(record, adjacent, dict(prior, **bad)) == policy.WAIT_GAIN
    state = {"book": {BTC: {"holding": {"net": "1"}}}}
    assert policy.settled_exit(state, BTC, state["book"], t) == {}
    assert policy.settled_exit(state, BTC, {BTC: {"pending": True}}, t) == {}
    assert policy.settled_exit(state, BTC, {}, t) == {"settledExits": {BTC: {"at": t}}}
