"""同一安装入口连续两次换包。仅替换 GitHub 传输，不传凭证。"""

from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

import pytest
from test_components import CHECK, ModelGit, command, strategy_git
from test_strategy_library import action

from autosali.abi.contracts import Grid
from autosali.abi.runtime import Round, Snapshot
from autosali.settings import Rejected
from autosali.strategies.intent import Policy
from autosali.strategies.library import StrategyLibrary
from autosali.updates import components, model_library
from autosali.updates.manager import Manager
from autosali.updates.payload import decode, sha

ROOT = Path(__file__).resolve().parents[1] / "docs/components-v1/abi"
SYMS = [x + "-USDT-SWAP" for x in ("BTC", "DOGE", "ETH", "SOL", "XRP", "ADA", "DOT", "LTC")]
T = 1796083200000


def example(n):
    raw = (ROOT / f"model-{n}.json").read_bytes()
    strategy = Policy.parse(decode((ROOT / f"strategy-{n}.json").read_bytes()))
    return raw, strategy


def sample(n=1):
    raw, rule = example(n)
    entry = {"digest": sha(raw), "bytes": len(raw), "manifest": decode(raw)["manifest"]}
    return components.verify(raw, entry, "model"), rule


def bars(symbol, target=T, last=2):
    return [
        {
            "symbol": symbol,
            "openMs": target - (4 - i) * 60000,
            "confirmed": True,
            "readyMs": target - 20000,
            "close": p,
            "volume": 1,
        }
        for i, p in enumerate([1, 1, last])
    ]


def test_two_releases_and_offline_selection(tmp_path, monkeypatch):
    manager = Manager(tmp_path, tmp_path)
    library = StrategyLibrary(tmp_path)
    packages, policies, frozen = [], [], []
    for n in (1, 2):
        raw, rule = example(n)
        policies.append(rule)
        packages.append(decode(raw))
        key = sha(raw)
        ModelGit(*packages, revision=n).attach(monkeypatch)
        strategy_git(monkeypatch, *policies, revision=n)
        manager.execute(CHECK)
        state = library.execute({"op": "check"})
        manager.execute(command(manager.report(), key, "install"))
        state = library.execute(action("install", state, rule))
        assert (
            state["selected"] != rule.digest and manager.report()["components"]["selected"] != key
        )
        manager.execute(command(manager.report(), key, "select"))
        model = model_library.active(tmp_path, planning=True)
        assert model_library.active(tmp_path) is None
        h = rule.horizonSeconds
        if n == 2:
            with pytest.raises(Rejected, match="周期"):
                Snapshot(model.capability(h), library.policy(), 5)
        library.execute(action("select", state, rule))
        snap = Snapshot(model.capability(h), library.policy(), 5)
        frozen.append((model, snap))
        r = Round(snap, T, SYMS)
        for name in SYMS:
            p = model.predict(name, h, T, T - 2500, bars(name))
            intent = r.register(name, p, T - 1000, {}, D(10))
            assert intent.action == "enter" and intent.strategy == rule.digest
        occupied = set()
        for name in r.ranked():
            intent = r.decisions[name].intent
            if len(occupied) == 5:
                with pytest.raises(Rejected, match="席位"):
                    r.consume(name, intent, T, occupied, verified=True, scope="offline")
                continue
            with pytest.raises(Rejected, match="用途"):
                r.consume(name, intent, T, occupied, verified=True, scope="okx-demo")
            r.consume(name, intent, T, occupied, verified=True, scope="offline")
            occupied.add(name)
            with pytest.raises(Rejected, match="消费"):
                r.consume(name, intent, T, occupied, verified=True, scope="offline")
        assert len(occupied) == 5
    monkeypatch.setattr("autosali.strategies.source.check", lambda: pytest.fail("回退访问网络"))
    monkeypatch.setattr(
        "autosali.updates.model_source.ModelSource._read", lambda *a: pytest.fail("联网")
    )
    model, snap = frozen[0]
    manager.execute(command(manager.report(), snap.capability.digest, "rollback"))
    library.execute(action("rollback", library.execute({"op": "status"}), snap.policy))
    assert (
        model_library.active(tmp_path, planning=True) == model and library.policy() == snap.policy
    )
    assert frozen[-1][1].policy.horizonSeconds == 1260
    assert frozen[-1][0].predict(SYMS[-1], 1260, T, T - 3000, bars(SYMS[-1])).mean == 20


def test_reject_bad_route_unsupported_abi_and_late_receipts():
    model, rule = sample()
    cap = model.capability(900)
    first, second = SYMS[:2]
    with pytest.raises(Rejected, match="目标币"):
        model.predict(first, 900, T, T - 1500, bars(second))
    p = model.predict(second, 900, T, T - 1500, bars(second))
    assert p.mode == "extrapolated"
    r = Round(Snapshot(cap, rule, 5), T, SYMS)
    for fault in [
        replace(p, symbol=first),
        replace(p, mode="native"),
        replace(p, q05=D(1000)),
        replace(p, scope="okx-demo"),
        replace(p, probability=D("NaN")),
    ]:
        with pytest.raises(Rejected):
            r.register(second, fault, T - 500, {}, D(10))
    with pytest.raises(Rejected, match="落账"):
        r.register(second, p, T, {}, D(10))
    with pytest.raises(Rejected, match="外推"):
        replace(rule, allowExtrapolation=False).accepts(cap, second, T)
    with pytest.raises(Rejected, match="过期"):
        replace(rule, validUntilMs=T + 900000).accepts(cap, second, T + 900000)
    for bad in (
        {"engine": "exec"},
        {"url": "https://invalid"},
        {"maxPositions": 6},
        {"rebalanceEvery": True},
        {"symbols": [first]},
        {"horizons": [900, 900]},
        {"validUntilMs": T},
    ):
        assert components.reason("strategy", {**rule.entry()["rule"], **bad})
    assert Grid(900, 84600000).next(T + 84600000) == T + 86400000
