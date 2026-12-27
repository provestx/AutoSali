"""合成小时线和纯数据包，绝不加载用户账户或训练模型。"""

from decimal import Decimal

import pytest
from test_update import fixture

from autosali.demo_session_signal import closed_hours, forecast, frozen_weights
from autosali.market import HOUR
from autosali.settings import Rejected
from autosali.updates.inference import probability
from autosali.updates.manager import Manager
from autosali.updates.payload import sha

T = 500_000 * HOUR
SYMBOL = "BTC-USDT-SWAP"


def bars():
    return [
        [str(T - (26 - i) * HOUR), "99", str(101 + i), "98", str(100 + i), "1", "1", "1", "1"]
        for i in range(26)
    ]


def test_uses_exact_feature_signature_without_latest_close_leakage():
    rows = bars()
    weights = {
        "clip": 6,
        "intercept": 0,
        "center": [0] * 6,
        "scale": [1] * 6,
        "weights": [1] * 6,
    }
    p = probability(weights, [float(x) for x in range(100, 125)])
    result = forecast(weights, SYMBOL, T, list(reversed(rows)))
    assert result.probability_up == p
    assert result.upper == 125 and result.lower == 98
    assert result.close == 125 and result.atr > Decimal(0)
    rows[-1][2] = rows[-1][4] = "130"
    rows.append([str(T), "130", "130", "130", "130", "0", "0", "0", "0"])
    second = forecast(weights, SYMBOL, T, rows)
    assert second.probability_up == p and second.close == 130 and second.upper == 125


def test_hour_window_rejects_stale_missing_future_and_conflicting_bars():
    rows = bars()
    assert len(closed_hours(SYMBOL, T, [*rows, rows[-1]])) == 26
    for damaged in (
        rows[1:],
        rows[:-1],
        rows[:7] + rows[8:],
        [*rows, [str(T), *rows[-1][1:]]],
        [*rows, [*rows[-1][:-1], "0"]],
        [*rows, [*rows[-1][:4], "122", *rows[-1][5:]]],
    ):
        with pytest.raises(Rejected):
            closed_hours(SYMBOL, T, damaged)


def test_only_independently_pinned_installed_copy_and_revalidation(tmp_path, monkeypatch):
    raw = fixture()
    digest = sha(raw)
    Manager(tmp_path, tmp_path).import_model(raw, digest)
    with pytest.raises(Rejected, match="ProvMO"):
        frozen_weights(tmp_path)
    # 只在这个测试里把冻结摘要替换成有相同结构的合成包。
    monkeypatch.setattr("autosali.demo_session_signal.PIN", digest)
    assert frozen_weights(tmp_path)["weights"] == [0] * 6
    (tmp_path / "updates" / "models" / digest / "model.json").write_bytes(b"{}")
    with pytest.raises(Rejected, match="变化"):
        frozen_weights(tmp_path)
