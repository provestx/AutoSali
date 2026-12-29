"""隔离的离线组合入口。真实权重只从显式提供的仓外文件读取。"""

import copy
import os
from pathlib import Path

import pytest

from autosali.settings import Rejected
from autosali.updates.payload import decode, read
from autosali.updates.research_replay import (
    BTC,
    ETH,
    FLAGS,
    HEADS,
    QUANTILES,
    base_forecast,
    compose,
)

T = 1784102400000


def expert_row(t=T):
    heads = {}
    for name, values in zip(
        HEADS,
        [
            (0.488, 0.1, -26.0, -0.2, 25.0),
            (0.519, -0.3, -19.0, -0.7, 20.0),
            (0.515, 0.6, -25.0, -0.5, 24.0),
            (0.487, 0.2, -23.0, -0.6, 22.0),
        ],
        strict=True,
    ):
        heads[name] = {
            "target_start_ms": t,
            "ready_ms": t - 8000,
            "cutoff_ms": t - 60000,
            "ok": True,
            **dict(zip(("p_up", "return_bps", *QUANTILES), values, strict=True)),
        }
    return {
        "symbol": BTC,
        "target_start_ms": t,
        "horizon_seconds": 900,
        "window_months": 24,
        "as_of_ms": t - 5000,
        "heads": heads,
    }


def example_bars():
    def group(n, symbol, price):
        data = []
        for j in range(n):
            t = T - (n + 1 - j) * 60000
            data.append(
                {
                    "open_ms": t,
                    "close": price * (1 + (0.001 * ((7 * j) % 17) - 0.008) + 0.0001 * j),
                    "volume": 400 + 37 * j % 101,
                    "confirmed": True,
                    "received_ms": t + 60930,
                    "ready_ms": t + 60955,
                }
            )
        return {"symbol": symbol, "bars": data}

    return {
        "primary": group(61, BTC, 50000),
        "secondary": group(31, ETH, 2000),
        "target_start_ms": T,
        "as_of_ms": T - 5000,
        "horizon_seconds": 900,
    }


def test_independent_probability_direction_mean_and_quantiles():
    row = expert_row()
    result = compose(row)
    assert result["probability_up"] == 0.488 and not result["raw_up"] and result["decision_up"]
    assert result["return_bps"] == 0.6 and result["quantile_sources"] == [HEADS[1], HEADS[3]]
    assert result["target_end_ms"] == T + 900000 and result["input_cutoff_utc_ms"] == T - 60000
    assert result["q05_bps"] == pytest.approx(-20.35)
    assert all(result[k] == v for k, v in FLAGS.items())
    row["heads"][HEADS[2]]["return_bps"] += 1
    changed = compose(row)
    assert all(changed[k] == pytest.approx(result[k] + 1) for k in QUANTILES)


@pytest.mark.parametrize("mask", range(8))
def test_experts_fall_back_only_when_missing_or_unavailable(mask):
    item = expert_row()
    for j, src in enumerate(HEADS[1:]):
        if mask & (1 << j):
            item["heads"][src] = None
    result = compose(item)
    assert result["decision_source"] == HEADS[0 if mask & 1 else 1]
    assert result["mean_source"] == HEADS[0 if mask & 2 else 2]
    assert result["quantile_sources"] == (
        [k for k in (HEADS[1], HEADS[3]) if item["heads"][k]] or [HEADS[0]]
    )
    item["heads"][HEADS[0]]["ok"] = False
    with pytest.raises(Rejected):
        compose(item)


@pytest.mark.parametrize(
    "field,value",
    [
        ("symbol", ETH),
        ("target_start_ms", T + 1),
        ("window_months", 12),
        ("as_of_ms", T - 4999),
        ("horizon_seconds", 180),
        ("label", True),
        ("horizon_seconds", 900.0),
    ],
)
def test_reject_different_grid_or_labels(field, value):
    with pytest.raises(Rejected):
        compose({**expert_row(), field: value})


@pytest.mark.parametrize(
    "field,value",
    [
        ("p_up", 0),
        ("return_bps", float("inf")),
        ("q95_bps", -100),
        ("ready_ms", T - 4999),
        ("cutoff_ms", T - 59999),
        ("ok", 1),
        ("ready_ms", True),
    ],
)
def test_expert_shape(field, value):
    row = expert_row()
    row["heads"][HEADS[2]][field] = value
    with pytest.raises(Rejected):
        compose(row)


def test_wrong_month_warmup_and_current_date():
    for t in (1777593600000 - 900000, 1785542400000, 1798502400000, 1785541500000):
        with pytest.raises(Rejected):
            compose(expert_row(t))
    row = expert_row(1777593600000)
    with pytest.raises(Rejected):
        compose(row)
    row["heads"][HEADS[1]] = None
    assert compose(row)["decision_source"] == HEADS[0]


@pytest.mark.skipif(not os.getenv("AUTOSALI_TEST_BASE_DIR"), reason="未提供仓外历史折")
def test_external_reference_and_negative_paths():
    directory = Path(os.environ["AUTOSALI_TEST_BASE_DIR"])
    raw = read(directory / "a-weights.json")
    expected = decode(read(directory / "a-verification.json"))["example"]
    digest = os.environ["AUTOSALI_TEST_BASE_SHA256"]
    request = example_bars()
    assert base_forecast(raw, digest, request) == expected
    assert base_forecast(raw, digest, dict(request, secondary=None))["source"] == "R"
    assert (
        base_forecast(raw, digest, dict(request, primary=None, secondary=None))["source"]
        == "constant"
    )
    for h in (180, 300, 900, 1800):
        ans = base_forecast(raw, digest, dict(request, horizon_seconds=h))
        assert ans["target_end_ms"] == T + 1000 * h and not ans["execution_enabled"]
    for field, value in (
        ("ready_ms", T),
        ("confirmed", False),
        ("volume", 0),
        ("open_ms", T),
        ("close", True),
    ):
        bad = copy.deepcopy(request)
        bad["secondary"]["bars"][-1][field] = value
        with pytest.raises(Rejected):
            base_forecast(raw, digest, bad)
    with pytest.raises(Rejected):
        base_forecast(raw, "0" * 64, request)
    with pytest.raises(Rejected):
        base_forecast(
            raw, digest, dict(request, target_start_ms=1798502400000, as_of_ms=1798502395000)
        )
