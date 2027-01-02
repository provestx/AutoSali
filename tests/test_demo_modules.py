"""纯本机目录和合成预测。不伪造 GitHub 签名、发单或访问专户。"""

from dataclasses import replace
from decimal import Decimal as D
from threading import Lock
from types import SimpleNamespace as NS

import pytest
from test_intent_abi import example
from test_pair_lifecycle import STEP, T

from autosali import flow_directional as fd
from autosali.abi.demo_flow import OPERATORS
from autosali.abi.flow_session import PairSession
from autosali.abi.pair_review import Journal, Quote
from autosali.abi.runtime import Round, Snapshot
from autosali.control import demo_modules as ui
from autosali.settings import Rejected
from autosali.strategies import modules as m
from autosali.strategies.contract import encode, sha

t = T - 4 * STEP
names = tuple(f"C{i}-USDT-SWAP" for i in range(6))


def entry(name, engine="directional.v1", bps=400):
    rule = replace(
        example(1)[1],
        id=name,
        engine="probability-mean.v1",
        coverCosts=True,
        longProbBps=5200,
        shortProbBps=4800,
        targetBps=bps,
    )
    module = {
        "schema": "strategy.module.v1",
        "engine": engine,
        "id": name,
        "version": rule.version,
        "minProtocol": "1.0.0",
        "beforeProtocol": "2.0.0",
        "predictions": sorted(m.ENGINES[engine]),
        "requires": sorted(m.FEATURES),
        "sizing": [m.DEFAULT] + ([m.CASH] if engine == "directional.v1" else []),
        "operations": sorted(m.OPS),
        "policySha256": rule.digest,
    }
    return {"module": module, "policy": rule.entry()["rule"]}


def setup():
    rows = [entry("one"), entry("two", "relative.v1"), entry("third", bps=300)]
    binding = NS(
        digests=("a" * 64, "b" * 64, "c" * 64, "d" * 64),
        scope=m.SCOPE,
        first=t - STEP,
        until=T,
        valid=lambda at: t <= at < T,
    )
    mat = NS(
        digest=sha(b"test"),
        binding=binding,
        entries=(
            None,
            {"artifactSha256": "b" * 64, "version": "example", "spec": {"native": [names[0]]}},
            {"artifactSha256": "c" * 64},
            {"artifactSha256": rows[1]["module"]["policySha256"]},
        ),
    )
    grant = {
        "manifest": mat.digest,
        "model": "b" * 64,
        "weights": "c" * 64,
        "operators": sha(encode(OPERATORS)),
        "native": [names[0]],
        "provides": sorted(m.ENGINES["relative.v1"]),
        "sizing": [m.DEFAULT, m.CASH],
        "first": t - STEP,
        "until": T,
        "protocol": m.PROTOCOL,
    }
    return (
        mat,
        {"entries": rows, "revision": 1, "revoked": []},
        {"entries": [grant], "revision": 1, "revoked": []},
    )


def test_library_install_restore_revoke(tmp_path, monkeypatch):
    mat, s, g = setup()
    monkeypatch.setattr(m, "discover", lambda: (s, g, ("a", "b")))
    path = tmp_path / "parts"
    lib = m.Library(path)
    opts, _ = lib.check(mat, t)
    a, b, c = opts.values()
    assert a.rule.id == "one" and c.rule.targetBps == 300
    with pytest.raises(Rejected):
        b.frozen(m.CASH)
    first = lib.snapshot()
    lib.select(first, a)
    with pytest.raises(Rejected):
        lib.select(first, c)
    lib.select(lib.snapshot(), c)
    lib = m.Library(path)
    lib.select(lib.snapshot(), a, rollback=True)
    assert lib.load(mat, t, a.frozen(m.CASH)) == a
    s.update(revision=2, revoked=[a.key])
    with pytest.raises(Rejected):
        lib.load(mat, t, a.frozen(m.DEFAULT))
    s.update(revision=3, revoked=[])
    with pytest.raises(Rejected):
        lib.check(mat, t)


@pytest.mark.parametrize("bad", ["model", "weights", "operators", "protocol", "manifest", "until"])
def test_mismatch(bad):
    mat, s, g = setup()
    g["entries"][0][bad] = t if bad == "until" else "8" * 64
    with pytest.raises(Rejected):
        m.resolve(mat, s, g, t)


@pytest.mark.asyncio
async def test_window_and_rollback(tmp_path, monkeypatch):
    mat, s, g = setup()
    library = m.Library(tmp_path / "parts")
    options = m.resolve(mat, s, g, t)
    monkeypatch.setattr(ui, "_load", lambda *_: (library, options, ("s", "g")))
    monkeypatch.setattr(ui, "now_ms", lambda: t - 1)
    control = NS(
        managed=True,
        window=True,
        demo=NS(require_strategy_selection=lambda: None, revision=3),
        account=None,
        stopping=False,
        lease=NS(heartbeat=lambda: None),
        window_request=lambda *_: None,
    )

    async def call(action, **params):
        result = await ui.dispatch(
            control,
            dict(op="demoModules", action=action, version="0.2.2", manifest=mat.digest, **params),
            "window",
            None,
        )
        return result["modules"]

    monkeypatch.setattr(ui, "Library", lambda: m.Library(tmp_path / "parts"))
    assert (await call("restore"))["active"] == ""
    state = await call("list")
    key = state["options"][0]["choice"]["module"]
    state = await call("install", generation=0, confirmed=True, key=key)
    assert state["active"] == key and state["canRollback"]
    control.module_offer = None
    library = m.Library(tmp_path / "parts")
    saved = await call("restore")
    assert saved["active"] == key and saved["generation"] == 1
    assert any(row["choice"]["module"] == key for row in saved["options"])

    def refused():
        raise Rejected("busy")

    control.demo.require_strategy_selection = refused
    with pytest.raises(Rejected):
        await call("rollback", generation=1, confirmed=True, key="")
    control.demo.require_strategy_selection = lambda: None
    await call("list")
    state = await call("rollback", generation=1, confirmed=True, key="")
    assert state["active"] == "" and state["generation"] == 2

    import asyncio
    from threading import Event

    started, release = Event(), Event()

    def delayed(*args):
        started.set()
        release.wait(3)
        return library, options, ("s", "g")

    monkeypatch.setattr(ui, "_load", delayed)
    pending = asyncio.create_task(call("list"))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        with pytest.raises(Rejected, match="正在核验其他组件"):
            await call("list")
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert not control.parts_busy and control.module_offer is None
    finally:
        release.set()

    def timeout(*args):
        raise TimeoutError

    monkeypatch.setattr(ui, "_load", timeout)
    with pytest.raises(Rejected, match="超时"):
        await call("list")
    assert not control.parts_busy
    monkeypatch.setattr(ui, "_load", delayed)
    assert (await call("list"))["options"]

    def changed(*args):
        control.demo.revision += 1
        return delayed()

    monkeypatch.setattr(ui, "_load", changed)
    with pytest.raises(Rejected, match="已变化"):
        await call("install", generation=2, confirmed=True, key=key)
    assert library.snapshot() == (2, None, key)
    assert (await call("list"))["selectionIssue"] and control.module_offer is None


def test_scope_digest_and_budget():
    mat, s, g = setup()
    g["entries"][0]["sizing"] = [m.DEFAULT]
    option = next(iter(m.resolve(mat, s, g, t).values()))
    assert m.valid_choice(option.frozen(m.DEFAULT))
    with pytest.raises(Rejected):
        option.frozen(m.CASH)
    s["entries"][0]["policy"]["targetBps"] = 200
    with pytest.raises(Rejected):
        m.resolve(mat, s, g, t)


def fixture(side, edge, *, t=t, names=names, prior=None, capacity=None, raw=False):
    from autosali.abi import flow_runtime
    from autosali.abi.forecast_group import HORIZONS, ForecastReceipt, ForecastSpec
    from autosali.abi.group_host import _group
    from autosali.abi.pair_inputs import supplement

    mat, strategies, g = setup()
    selection = mat.binding.digests
    manifest = mat.digest
    pin = sha(b"input")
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
    directions = side
    for name in names:
        side = directions[name] if isinstance(directions, dict) else directions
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
            "capacity_q10_usdt_0": (capacity or {}).get(name, 5000),
            "capacity_q10_usdt_5": 5000,
        }
        for h in HORIZONS:
            for key, v in {
                "prob": 0.7 if side == 1 else 0.3,
                "direction": side,
                "mean": side * edge,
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
    if raw:
        return rows, marks
    j = prior if prior is not None else Journal()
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

    return mat, strategies, g, forecast, quotes


@pytest.mark.parametrize("side,edge", [(1, 100), (-1, 100), (1, 5), (-1, 5)])
def test_projection_and_five_seats(side, edge):
    mat, s, g, f, quotes = fixture(side, edge)
    pair = PairSession.__new__(PairSession)
    pair._published = f
    pair._lock = Lock()
    pair.clock = lambda: (t, 0)
    pair._committed = t - 1000
    with pytest.raises(Rejected):
        pair.take_group(f)
    for opt in list(m.resolve(mat, s, g, t).values())[::2]:
        cap, rows = fd.inputs(mat, opt, f, Journal(), t, t - 1000)
        assert cap.scope == "offline"
        r = Round(Snapshot(cap, opt.rule, 5), t, rows)
        for q in quotes:
            p, row = rows[q.symbol]
            _, total, _ = fd.costs(p, row, q, D(1), t, D(300))
            r.register(q.symbol, p, t - 1000, {}, total)
            with pytest.raises(Rejected):
                fd.costs(p, row, q, D(1), t + 5000, D(300))
        assert len(r.ranked()) == (6 if edge == 100 else 0)
        occupied = set()
        for sym in r.ranked()[:5]:
            i = r.decisions[sym].intent
            assert i.target_bps == side * opt.rule.targetBps
            r.consume(sym, i, t, occupied, verified=True, scope="offline")
            occupied.add(sym)
        if edge == 100:
            last = r.ranked()[0]
            with pytest.raises(Rejected):
                r.consume(
                    last, r.decisions[last].intent, t, occupied, verified=True, scope="offline"
                )
        with pytest.raises(Rejected):
            fd.inputs(mat, opt, replace(f, journal_pin="1" * 64), Journal(), t, t - 1000)


@pytest.mark.parametrize("budget", [m.DEFAULT, m.CASH])
def test_start_router_and_frozen_record(tmp_path, monkeypatch, budget):
    from threading import Event

    from autosali import demo_pair
    from autosali.abi.forecast_group import REVIEW
    from autosali.control.demo import DemoController
    from autosali.demo_fifteen import restore_policy

    mat, s, g = setup()
    mat.entries[1]["version"] = "0.2.2"
    mat.entries[3]["spec"] = s["entries"][1]["policy"]
    mat.binding.grid = REVIEW
    mat.binding.seats = 5
    monkeypatch.setattr(m, "discover", lambda: (s, g, ("one", "two")))
    lib = m.Library(tmp_path / "modules")
    monkeypatch.setattr(m, "Library", lambda: lib)
    option = next(iter(lib.check(mat, t)[0].values()))
    lib.select(lib.snapshot(), option)
    choice = option.frozen(budget)
    control = DemoController.__new__(DemoController)
    control.revision = "b" * 32
    control.task = NS(done=lambda: False)
    control.connected = True
    control.busy = None
    control.closed = False
    control.cancelled = Event()
    control.wake = Event()
    status = {
        "source": "okx_demo",
        "orderAccess": False,
        "verified": True,
        "canFifteen": True,
        "pending": False,
        "hasPosition": False,
        "finishing": False,
    }
    control.snapshot = lambda: status
    control.session = NS(snapshot=control.snapshot, pair_minute=lambda _, **kw: kw)
    request = {
        "op": "demoPair",
        "confirmed": True,
        "revision": control.revision,
        "version": "0.2.2",
        "manifest": mat.digest,
        "seats": 1,
        "historical": True,
        "moduleChoice": choice,
    }
    control.accept(request)
    opts = control._operate(*control.pending)
    assert opts["confirmed"] and opts["choice"] == choice and not opts["fast_finish"]
    monkeypatch.setattr(demo_pair, "FlowMarket", lambda **kw: NS(materials=mat, close=lambda: None))
    api = NS(timeline_ms=lambda: t - 100)
    run = demo_pair.PairRun(
        api=api,
        root=tmp_path,
        **{k: v for k, v in opts.items() if k not in ("confirmed", "fast_finish")},
    )
    assert type(run.orders) is fd.Directional and run.authorized(api, run.target)
    assert (run.target == -1) == (budget == m.CASH)
    record = run.record(t)
    assert restore_policy(record, mat.digest) == option.rule
    assert demo_pair.identity(record)["moduleChoice"] == choice
    record["pair"]["moduleChoice"]["policy"] = "0" * 64
    with pytest.raises(Rejected):
        demo_pair.identity(record)
    assert run.record(t)["pair"]["moduleChoice"] == choice
    old = demo_pair.PairRun(api=api, root=tmp_path, version="0.2.2", manifest=mat.digest, seats=2)
    assert "moduleChoice" not in demo_pair.identity(old.record(t))
    assert old.orders.group_size == 2 and old.target == 10
    run.close()
    assert not run.authorized(api, run.target)
    old.close()
