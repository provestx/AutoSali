"""合成报价和预测，不访问行情、交易所、账户或缓存。"""

from decimal import Decimal as D
from types import SimpleNamespace as NS

from test_pair_lifecycle import NAMES, STEP, T

from autosali.abi.pair_cycle import Frame
from autosali.abi.pair_review import Inventory, Journal, Limits, Quote
from autosali.strategies.pair_net import PairNet, _signal, screening


def sample(monkeypatch, *, capacity=1000, edge=1000, relative=1000):
    strategy = PairNet.__new__(PairNet)
    strategy.policy = NS(
        validUntilMs=T + STEP,
        targetBps=400,
        floorBps=1,
        comparisonBps=10,
        longProbBps=5500,
        shortProbBps=4500,
        tailBps=50,
    )
    strategy.journal = Journal()
    strategy.checkpoint = "a" * 64
    strategy.extra = dict.fromkeys(NAMES, D(1))
    groups = tuple(
        NS(receipt=NS(symbol=s, input_sha256="b" * 64), expires_ms=T + 5000) for s in NAMES
    )
    quotes = tuple(
        Quote(
            s, *map(D, ["1", "1", "1", "0.01", "100", "99.99", "100.01", "10", "10", "5", "1"]), T
        )
        for s in NAMES
    )
    inv = Inventory((), (), frozenset(NAMES), D(10000), D(10000), T, True, True, True)
    frame = Frame(T, T, groups, inv, quotes, Limits(5, 1000, 5000, 5000, STEP))
    signals = {}
    for name, sign in zip(NAMES, (1, -1), strict=True):
        row = dict.fromkeys(
            ("c31_usdt", "capacity_q10_usdt_0", "capacity_q10_usdt_5", "q15"), capacity
        )
        row.update(value_bp=-sign * relative, memory_bp=0, exit_risk=0, tail_any=0, hedge=sign == 1)
        head = NS(
            probability=D("0.6") if sign == 1 else D("0.4"),
            mean_bps=sign * D(edge),
            q05_bps=D(-10),
            q95_bps=D(10),
        )
        signals[name] = _signal(head, row, strategy.policy)
    monkeypatch.setattr(strategy, "_signals", lambda f, counts: signals)
    return strategy, frame, signals


def test_screen_reasons_and_valuation_replay(monkeypatch):
    for opts, key in [
        ({"capacity": 10}, "组合·取整后不足最小数量"),
        ({"edge": 2}, "组合·单边收益不足以覆盖成本"),
        ({"relative": 0}, "组合·净收益不为正"),
        ({}, "净收益为正"),
    ]:
        strategy, frame, signals = sample(monkeypatch, **opts)
        intents, value = strategy._plan(frame)
        with screening() as counts:
            assert strategy(frame) == intents
            assert counts["组合总数"] == counts[key] == 1
            if value:
                before = counts.copy()
                assert strategy.value_change(frame, strategy.checkpoint, value.changes) == value
                assert (
                    strategy._value(
                        frame, value.changes, signals, {q.symbol: q for q in frame.quotes}
                    )
                    == value
                )
                assert counts == before
        assert bool(intents) == (key == "净收益为正")


def test_contract_counts_and_isolation(monkeypatch):
    strategy, frame, _ = sample(monkeypatch, edge=0)
    with screening() as counts:
        assert not strategy(frame)
        assert counts["合约·方向概率或预期收益未达标"] == counts["合约总数"] == 2
        assert counts["组合总数"] == 0
    strategy(frame)
    assert counts["合约·方向概率或预期收益未达标"] == 2


def test_late_decision_keeps_its_time_and_cannot_issue(monkeypatch):
    from threading import Event, Lock

    from autosali.demo_pair import PairRun
    from autosali.flow_market import FlowMarket

    strategy, frame, _ = sample(monkeypatch, edge=0)
    market = FlowMarket.__new__(FlowMarket)
    market._lock, market._stop, market._thread = Lock(), Event(), object()
    market._feed = NS(clock=lambda: (T + 2000, 0))
    forecast = NS(target_ms=T)
    market._price = T, {"A": 1}, forecast
    market._status = {
        "targetMs": T + STEP,
        "warmKnown": False,
        "history": 0,
        "mature": 0,
        "reason": "准备",
        "pool": 0,
        "ready": 0,
        "valuation": False,
    }
    market._last_round = {
        "targetMs": T,
        "history": 96,
        "historyUsed": 96,
        "mature": 0,
        "issued": True,
        "valuation": True,
    }

    def decide(**kwargs):
        assert not strategy(frame)
        return NS(action="FLAT", reason="无合格配对")

    market._pair = NS(published=forecast, decide=decide)
    market.decide(
        journal=Journal(),
        inventory=frame.inventory,
        quotes=frame.quotes,
        limits=frame.limits,
        additional_bps={"A": 1},
        quote_counts={"预测·有效报价": 2},
    )
    market._price = (0, {}, None)
    run = NS(closed=Event(), orders=NS(plan=None), market=market)
    session = NS(_view={}, _state={})
    PairRun.poll(run, session)
    view = session._view
    assert view["pairDecisionTarget"] == view["pairScreenTarget"] == T
    assert view["pairScreenCounts"]["合约·方向概率或预期收益未达标"] == 2
    assert view["pairScreenCounts"]["预测·有效报价"] == 2
    assert view["nextTargetAt"] == T + STEP and not view["pairWarmKnown"]
    assert view["pairLastRound"]["valuation"] and not view["pairValuation"]
    assert not market.published and run._progress["issuedMs"] == 0 and not market.additional_bps
