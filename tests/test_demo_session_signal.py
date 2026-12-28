"""合成小时线和纯数据包，绝不加载用户账户或训练模型。"""

from decimal import Decimal

import pytest
from test_update import fixture

from autosali.demo_session_signal import closed_hours, forecast, research_decision
from autosali.market import HOUR
from autosali.settings import Rejected
from autosali.updates.inference import probability
from autosali.updates.manager import Manager
from autosali.updates.payload import sha

T = 500_016 * HOUR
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
    assert result.close == Decimal(124)
    rows[-1][2] = rows[-1][4] = "130"
    rows.append([str(T), "130", "130", "130", "130", "0", "0", "0", "0"])
    second = forecast(weights, SYMBOL, T, rows)
    assert second == result
    with pytest.raises(Rejected, match="北京时间 08 时"):
        forecast(weights, SYMBOL, T + HOUR, rows[:-1])
    with pytest.raises(Rejected, match="历史研究"):
        forecast({**weights, "purpose": "offline_history_only"}, SYMBOL, T, rows)


def test_hour_window_rejects_stale_missing_future_and_conflicting_bars():
    rows = bars()
    assert len(closed_hours(SYMBOL, T, [*rows, rows[-1]])) == 25
    for damaged in (
        rows[1:],
        rows[:-2],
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
        research_decision(tmp_path)
    # 只在这个测试里把冻结摘要替换成有相同结构的合成包。
    monkeypatch.setattr("autosali.demo_session_signal.PIN", digest)
    decision = research_decision(tmp_path)
    assert decision.forecast.probability_up == 0.5
    assert decision.forecast.at_ms == 1725148800000
    assert decision.proposal is None
    (tmp_path / "updates" / "models" / digest / "model.json").write_bytes(b"{}")
    with pytest.raises(Rejected, match="变化"):
        research_decision(tmp_path)


def test_history_worker_never_inherits_credentials_or_accepts_trading_data(tmp_path, monkeypatch):
    import json
    import subprocess
    from types import SimpleNamespace

    from autosali import demo_history

    calls = []

    def run(argv, **options):
        assert options["env"] == {"AUTOSALI_ENV": "demo"}
        assert options["stdin"] == options["stderr"] == subprocess.DEVNULL
        assert argv[1:] == ["-I", "-B", "-m", "autosali.demo_history", str(tmp_path)]
        calls.append("read")
        return SimpleNamespace(stdout=json.dumps(data).encode())

    monkeypatch.setattr(demo_history.subprocess, "run", run)
    data = [
        demo_history.PIN,
        "BTC-USDT-SWAP",
        1725148800000,
        0.5,
        demo_history.WEIGHTS,
        ["100"] * 25,
    ]
    assert demo_history.read_history(tmp_path).proposal is None
    for index, corrupt in (
        (0, "0" * 64),
        (1, "unregistered"),
        (2, 1798502400000),
        (3, None),
        (4, "f" * 64),
        (5, ["100"] * 24),
    ):
        previous = data[index]
        data[index] = corrupt
        with pytest.raises(Rejected):
            demo_history.read_history(tmp_path)
        data[index] = previous
    data.append({"order_allowed": True})
    with pytest.raises(Rejected):
        demo_history.read_history(tmp_path)
    assert len(calls) == 8
