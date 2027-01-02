"""模拟专户只读合约目录和报价，不访问外部网络或账户。"""

from collections import Counter
from decimal import Decimal as D
from types import SimpleNamespace as NS

import pytest
from test_demo_api import Exchange
from test_local_risk import T

from autosali import demo_scan, flow_orders
from autosali.demo_pair import PairRun
from autosali.okx.demo import DemoError
from autosali.okx.wire import Endpoint

NAMES = tuple(f"Z{i:02d}-USDT-SWAP" for i in range(45))
A, B, C = NAMES[:3]


def product(name):
    return {
        "instId": name,
        "instType": "SWAP",
        "instCategory": "1",
        "settleCcy": "USDT",
        "ctType": "linear",
        "state": "live",
        "expTime": "",
        "ctValCcy": name.split("-")[0],
        "ctMult": "1",
        "ruleType": "normal",
        "listTime": "1500000000000",
        "ctVal": "1",
        "lotSz": "1",
        "minSz": "1",
        "tickSz": "0.01",
        "lever": "5",
    }


def ticker(name, **changes):
    return {
        "instId": name,
        "instType": "SWAP",
        "ts": str(T),
        "bidPx": "99.99",
        "askPx": "100.01",
        "bidSz": "15",
        "askSz": "20",
        "volCcy24h": "20000",
    } | changes


@pytest.fixture
def host():
    with Exchange().api() as api:
        api._fifteen = PairRun.__new__(PairRun)
        api._running = True
        api._ready = lambda: None
        api._reader.server_ms = lambda: T
        public = [product(k) for k in NAMES]
        private = [p.copy() for p in public]
        batches = []
        calls = Counter()

        def read(route, instType):
            assert instType == "SWAP"
            calls[route] += 1
            if route == Endpoint.TICKERS:
                return batches.pop(0)
            return {Endpoint.PUBLIC: public, Endpoint.PRODUCTS: private}[route]

        api._reader.get = read
        api._pair_catalog = lambda: [
            read(route, "SWAP") for route in (Endpoint.PUBLIC, Endpoint.PRODUCTS)
        ]
        yield api, public, private, batches, calls
        assert not api._submitted


def test_43_forecasts_first_snapshot_cannot_veto_current_quote(host):
    api, _, _, batches, calls = host
    names = set(NAMES[:43])
    old = [ticker(k, ts=str(T - 5000)) if i < 14 else ticker(k) for i, k in enumerate(NAMES)]
    fresh = [ticker(k) for k in NAMES]
    batches.extend([old, fresh])
    products, _, _ = demo_scan.discover(api._reader, isolate=True)
    first = demo_scan.quotes(api._reader, products)
    before = flow_orders.quotes(api._reader, {k: products[k] for k in first})
    assert len(names & {q.symbol for q in before}) == 29 and calls[Endpoint.TICKERS] == 2
    calls.clear()
    batches.append(fresh)
    result = api.pair_quotes(names, set(), T + 5000, {})
    assert names == {q.symbol for q in result} == api._scan_products.keys()
    assert calls == {Endpoint.TICKERS: 1, Endpoint.PUBLIC: 1, Endpoint.PRODUCTS: 1}
    print("相同末次快照下的有效报价，旧路径 29/43，新路径 43/43")


def test_real_scope_and_diagnostics(host):
    api, _, _, batches, calls = host
    names = NAMES[:43]
    held = NAMES[43]
    rows = [ticker(k) for k in NAMES]
    for i in range(14):
        rows[i]["ts"] = str(T - 5000)
    rows[14]["bidSz"] = "0"
    rows[15]["volCcy24h"] = ""
    batches.append(rows)
    market = NS(clock=lambda: (T, 0), funding_window_ms=(T, T + flow_orders.REVIEW.step))
    orders = flow_orders.Orders(NS(api=api, market=market, rule=NS(targetBps=398), seats=5))
    forecast = NS(
        target_ms=T,
        groups=[NS(receipt=NS(symbol=k)) for k in names],
        auxiliary=[
            {"symbol": k, "exit_risk": None if i >= 23 else 0, "hedge": i in (0, 24)}
            for i, k in enumerate(names)
        ],
    )
    account = NS(positions={held: NS(mark=D(101))}, balance=NS(equity=D(10000)), read_at_ms=T)
    session = NS(_view={})
    result = orders._market(session, account, forecast, dict.fromkeys(names, D(1)))
    assert result[held].mark == 101 and NAMES[44] not in result
    assert result[names[15]].bid_units > 0 and calls[Endpoint.TICKERS] == 1
    counts = session._view["pairQuoteCounts"]
    assert counts["对冲标记·预测总数"] == 2
    assert counts["对冲标记·风险及成本已知"] == 1
    assert counts["对冲标记·风险成本及报价齐全"] == 0
    assert counts["预测·总数"] == 43 and counts["持仓·有效报价"] == 1
    assert counts["风险及成本已知·总数"] == 23 and counts["风险及成本已知·报价过期"] == 14
    assert counts["预测·首档深度无效"] == 1 and counts["预测·有效报价"] == 28


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"ts": str(T - 5000)}, "报价过期"),
        ({"ts": str(T + 1)}, "报价时间超前"),
        ({"bidPx": "99.90"}, "价差超过10基点"),
        ({"bidPx": "100.01"}, "盘口倒挂或锁定"),
        ({"askPx": "100.011"}, "价格档位不符"),
        ({"askSz": "1.5"}, "数量步长不符"),
        ({"bidPx": ""}, "买卖价无效"),
        ({"askSz": "0"}, "首档深度无效"),
        ({"instType": "SPOT"}, "合约类型不符"),
    ],
)
def test_invalid_quote_local_only(host, change, reason):
    api, _, _, batches, calls = host
    batches.append(
        [ticker(A, **change), ticker(B, ts=str(T - 4999), bidPx="99.95", askPx="100.05"), ticker(C)]
    )
    report = {}
    assert {q.symbol for q in api.pair_quotes({A, B, C}, set(), T + 5000, report)} == {B, C}
    assert report["issues"] == {A: reason} and calls[Endpoint.TICKERS] == 1


def test_catalog_and_duplicate_isolation(host):
    api, public, private, batches, _ = host
    public[0]["tickSz"] = "0.1"
    private[1]["state"] = "suspend"
    private.append(private[2])
    private.pop(3)
    batches.append([ticker(NAMES[4])] * 2 + [ticker(NAMES[5])])
    report = {}
    assert len(api.pair_quotes(set(NAMES[:6]), set(), T + 5000, report)) == 1
    assert report["issues"] == {
        A: "公开与专户规格不一致",
        B: "专户规格不符",
        C: "专户清单重复",
        NAMES[3]: "专户清单缺失",
        NAMES[4]: "报价重复",
    }


@pytest.mark.parametrize("budget", [1000, 4000])
def test_required_leg_only_refresh_without_mixing_books(host, budget):
    api, _, _, batches, calls = host
    batches.extend([[ticker(B), ticker(C)], [ticker(A), ticker(B, bidSz="0"), ticker(C)]])
    report = {}
    market = api.pair_quotes({A, B, C}, {A}, T + budget, report)
    if budget == 1000:
        assert {q.symbol for q in market} == {B, C} and calls[Endpoint.TICKERS] == 1
    else:
        assert {q.symbol for q in market} == {A, C} and calls[Endpoint.TICKERS] == 2
        assert report["recovered"] == {A} and report["issues"] == {B: "首档深度无效"}


@pytest.mark.parametrize("guard", ["_write_hold", "_exits_only", "_unknown"])
def test_pending_account_blocks_before_public_reads(host, guard):
    api, _, _, _, calls = host
    setattr(api, guard, True)
    with pytest.raises(DemoError):
        api.pair_quotes({A, B}, set(), T + 5000, {})
    assert not calls


def test_public_feature_and_catalog_filters_are_still_required(host):
    from autosali.okx.features import Features

    api, public, _, batches, _ = host
    api.features = Features(clock=NS(now=lambda: T))
    live = [p.copy() for p in public]
    live[0]["ctVal"] = "2"
    live[1]["listTime"] = str(T - 60000)
    live.pop(2)
    api.features._get = lambda *a: live
    batches.append([ticker(k) for k in NAMES])
    report = {}
    assert [q.symbol for q in api.pair_quotes(set(NAMES[:4]), set(), T + 5000, report)] == [
        NAMES[3]
    ]
    assert report["issues"] == {A: "面值不符", B: "上市时间不足", C: "行情市场缺失"}
    assert set(api._scan_products) == {NAMES[3]}


def test_single_snapshot_cannot_recover_an_unchanged_stale_row(host):
    api, _, _, batches, calls = host
    batches.append([ticker(k, ts=str(T - 5000 if i < 14 else T)) for i, k in enumerate(NAMES)])
    report = {}
    got = api.pair_quotes(set(NAMES[:43]), set(), T + 5000, report)
    assert len(got) == 29 and calls[Endpoint.TICKERS] == 1
    assert Counter(report["issues"].values()) == {"报价过期": 14}


def test_retry_uses_new_clock_and_rejects_stale_replacement(host):
    api, _, _, batches, calls = host
    times = iter([T, T, T + 2])
    api._reader.server_ms = lambda: next(times)
    batches.extend([[ticker(A)], [ticker(A, ts=str(T - 4998)), ticker(B, ts=str(T + 2))]])
    report = {}
    result = api.pair_quotes({A, B}, set(), T + 5000, report)
    assert calls[Endpoint.TICKERS] == 2 and [q.symbol for q in result] == [B]
    assert report["issues"] == {A: "报价过期"}
    assert set(api._scan_products) == {B}


def test_plan_outside_forecast_expires_before_decision(host):
    api, _, _, batches, calls = host
    batches.extend([[ticker(A), ticker(B)], [ticker(A), ticker(B), ticker(C, ts=str(T - 4999))]])
    market = NS(clock=lambda: (T + 1, 0), funding_window_ms=(T, T + flow_orders.REVIEW.step))
    orders = flow_orders.Orders(NS(api=api, market=market, rule=NS(targetBps=398), seats=5))
    orders.plan = {"legs": [{"instId": B}, {"instId": C}]}
    forecast = NS(target_ms=T, groups=[NS(receipt=NS(symbol=A))], auxiliary=[])
    account = NS(positions={}, balance=NS(equity=D(10000)), read_at_ms=T)
    session = NS(_view={})
    assert set(orders._market(session, account, forecast, {})) == {A, B}
    counts = session._view["pairQuoteCounts"]
    assert calls[Endpoint.TICKERS] == 2 and counts["补读恢复"] == 0
    assert counts["待复核·总数"] == 2 and counts["待复核·决策时过期"] == 1
    assert counts["待复核·有效报价"] == 1 and counts["预测·有效报价"] == 1


def test_parallel_catalog_is_one_batch_only():
    from threading import Barrier

    from test_demo_api import response

    exchange = Exchange()
    barrier = Barrier(2)

    def catalog(request):
        barrier.wait(timeout=3)
        return response([product(A)])

    exchange.data["public/instruments"] = exchange.data["account/instruments"] = catalog
    with exchange.api() as api:
        api.verify()
        assert api._pair_catalog() == [[product(A)], [product(A)]]
        exchange.data["account/instruments"] = []
        exchange.data["public/instruments"] = [product(B)]
        assert api._pair_catalog() == [[product(B)], []]
    assert not exchange.posts


def test_prediction_coverage_is_distinct_from_tradable(host):
    from autosali.flow_directional import tradable

    api, public, private, batches, _ = host
    public.pop(0)
    private.pop(1)
    names = NAMES[:6]
    batches.append([ticker(n) for n in names if n != C])
    report = {}
    quotes = api.pair_quotes(set(names), set(), T + 5000, report)
    market = {q.symbol: q for q in quotes}
    forecast = NS(groups=[NS(receipt=NS(symbol=k)) for k in names], auxiliary=[])
    counts = Counter(flow_orders._quote_counts(report, forecast, {}, {}, set()))
    pool = dict.fromkeys(names, (None, {"exit_risk": 0}))
    fees = {names[3]: D(1), names[4]: D(1), names[5]: D("NaN")}
    selected = tradable(pool, market, fees, {}, counts, {names[4], names[5]})
    assert list(selected) == [names[4]] and tuple(pool) == names
    assert counts["预测·总数"] == 6 and counts["预测·目录交集"] == 4
    assert counts["预测·有效报价"] == 3 and counts["策略·交集候选"] == 1
    assert counts["预测·公开清单缺失"] == counts["预测·专户清单缺失"] == 1
