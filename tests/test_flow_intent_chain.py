"""隔离预测夹具，全程 synthetic，无账户和传输器。"""

from dataclasses import replace
from decimal import Decimal as D
from types import SimpleNamespace as NS

import pytest
from test_intent_abi import example
from test_pair_lifecycle import NAMES, STEP, T

from autosali.abi import demo_flow, flow_runtime
from autosali.abi.compatibility import PAIR_NET
from autosali.abi.forecast_group import HORIZONS, ForecastReceipt, ForecastSpec
from autosali.abi.group_host import _group
from autosali.abi.pair_inputs import supplement
from autosali.abi.pair_review import Inventory, Journal, Limits, Quote
from autosali.settings import Rejected
from autosali.strategies.contract import encode, sha
from autosali.strategies.pair_net import screening


@pytest.mark.parametrize("names", [NAMES, NAMES + ("SOL-USDT-SWAP",)])
def test_isolated_forecast_to_order_intent(names):
    t = T - 4 * STEP
    rule = replace(
        example(1)[1],
        engine="probability-mean.v1",
        coverCosts=True,
        longProbBps=5500,
        shortProbBps=4500,
        floorBps=5,
    )
    strategy = demo_flow.entry(
        "strategy", rule.id, rule.version, rule.digest, rule.entry()["rule"], (PAIR_NET,)
    )
    selection = ("a" * 64, "b" * 64, "c" * 64, sha(encode(strategy)))
    pin = sha(b"isolated input")
    manifest = sha(b"isolated material")
    materials = NS(
        binding=NS(digests=selection, seats=5),
        digest=manifest,
        entries=(None, None, None, strategy),
    )
    spec = ForecastSpec(
        model_version="example",
        weight_revision="example",
        model_sha256=selection[1],
        weight_sha256=selection[2],
        first_target_ms=t - STEP,
        until_ms=t + STEP * 2,
        not_before_ms=t - STEP,
        probability_source="prob",
        mean_source="mean",
        quantile_sources=("low", "mid", "high"),
        source_scope="okx-demo",
    )
    groups, rows, marks = [], [], []
    for name, side in zip(names, (1, -1, 1)[: len(names)], strict=True):
        receipt = ForecastReceipt(
            symbol=name,
            input_sha256=pin,
            target_ms=t,
            cutoff_ms=t - 60000,
            input_received_ms=t - 50000,
            ready_ms=t - 20000,
            issued_ms=t - 4000,
            received_ms=t - 3000,
            uncertainty_ms=0,
            synthetic=True,
        )
        row = {
            "inst_id": name,
            "minute": t // 60000,
            "adv": 100000,
            "q15": 100000,
            "width": 5,
            "exit_risk": 0.01,
            "tail_any": 0.02,
            "tail_source": "B9",
            "btc_rank_known": True,
            "short_score": -side * 100,
            "capacity_q10_usdt_0": 5000,
            "capacity_q10_usdt_5": 5000,
        }
        for h in HORIZONS:
            for key, v in {
                "prob": 0.7 if side == 1 else 0.3,
                "direction": side,
                "mean": side * 100,
                "lo": -60,
                "hi": 60,
                "q50_": 0,
                "q50_raw": 0,
                "projected": False,
                "event": 0.01,
            }.items():
                row[key + str(h // 60)] = v
        groups.append(_group(row, receipt, spec))
        rows.append(row)
        marks.append(
            {
                "inst_id": name,
                "minute": t // 60000,
                "value_bp": -side * 100,
                "memory_bp": 0,
                "hedge": side == 1,
                "c31_usdt": 5000,
            }
        )
    j = Journal()
    aux, digest = supplement(
        selection=selection,
        groups=groups,
        roster=names,
        target_ms=t,
        now_ms=t,
        input_sha256=pin,
        journal=j,
        forecasts=rows,
        marks=marks,
    )
    risk = NS(anchors=NS(input_sha256=sha(encode([manifest, selection, t, pin]))))
    forecast = flow_runtime.Forecast(
        selection, t, pin, tuple(groups), aux, digest, sha(j.checkpoint()), risk, b"", manifest
    )
    quotes = tuple(
        Quote(
            s, *map(D, ["1", "1", "1", "0.01", "100", "99.99", "100.01", "10", "10", "5", "1"]), t
        )
        for s in names
    )
    inventory = Inventory((), (), frozenset(names), D(10000), D(10000), t, True, True, True)

    def decide(cost=1, at=t, inv=inventory, available=names):
        return flow_runtime.decide(
            materials,
            forecast,
            journal=j,
            inventory=inv,
            limits=Limits(5, 398, 1990, 1000, STEP),
            quotes=quotes,
            additional_bps=dict.fromkeys(available, D(cost)),
            now_ms=at,
        )

    with screening() as counts:
        result = decide()
        assert result.action == "OPEN" and counts["净收益为正"] == len(names) - 1
        assert sorted(c.leg.units for c in result.changes) == [D(-3), D(3)]
    assert result.state == j and not forecast.trading_authority
    assert all(g.receipt.synthetic and not g.trading_authority for g in groups)
    with screening() as counts:
        assert (
            decide(200).action == "FLAT" and counts["组合·单边收益不足以覆盖成本"] == len(names) - 1
        )
    with screening() as counts:
        if len(names) == 3:
            subset = decide(available=names[:2])
            assert subset.action == "OPEN" and {c.leg.symbol for c in subset.changes} == set(
                names[:2]
            )
        else:
            with pytest.raises(Rejected, match="缺同格费用"):
                decide(available=names[:1])
        assert counts["合约·附加成本无效"] == 1
    assert not decide(inv=replace(inventory, risk_known=False)).changes
    with pytest.raises(Rejected):
        decide(at=t + STEP)
