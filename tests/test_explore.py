"""隔离模拟样本。无账户、无网络。"""

from decimal import Decimal as D

import pytest
from test_demo_modules import T, fixture, names, t
from test_pair_quotes import product

from autosali.abi import explore as x
from autosali.abi.forecast_group import REVIEW
from autosali.demo_session_orders import Account
from autosali.explore_preview import Tape, preview, stage_limit
from autosali.models import Side
from autosali.okx.account import Funds
from autosali.okx.wire import Endpoint as E
from autosali.strategies.contract import encode, sha
from autosali.strategies.modules import CASH, resolve


def sample(side=1, loss=60, adds=0, index=0):
    mat, s, g, f, quotes = fixture(side, 5)
    mat.binding.grid, mat.binding.seats = REVIEW, 5
    m = list(resolve(mat, s, g, t).values())[index]

    def grant(role, parent):
        raw = encode(
            {
                "schema": x.SCHEMA,
                "scope": x.SCOPE,
                "issuer": role,
                "parent": parent,
                "first": t,
                "until": T,
                "operations": sorted(x.BASE | ({x.ADD} if adds else set())),
                "maxGrossBps": 10000,
                "maxDeficitBps": loss,
                "maxAdds": adds,
            }
        )
        return raw, sha(raw)

    model = grant("model", m.grant)
    strategy = grant("strategy", m.key)
    confirmation = {
        "scope": x.SCOPE,
        "budget": x.SCHEMA,
        "fullBudget": True,
        "seats": 5,
        "modelPin": model[1],
        "strategyPin": strategy[1],
        "target": t,
    }
    return (
        {
            "material": mat,
            "registry": s,
            "grants": g,
            "target": t,
            "choice": m.frozen(CASH),
            "model": model,
            "strategy": strategy,
            "confirmation": confirmation,
            "revoked": [],
        },
        f,
        quotes,
    )


def tape(name, lev):
    fam = name[:-5]
    row = dict(
        product(name),
        instFamily=fam,
        groupId="1",
        maxLmtSz="500",
        maxMktSz="500",
        maxStopSz="500",
        maxTriggerSz="500",
    )
    return Tape(
        t,
        name,
        {
            E.PUBLIC: [row],
            E.PRODUCTS: [row],
            E.LEVERAGE: [
                {"instId": name, "mgnMode": "isolated", "posSide": "net", "lever": str(lev)}
            ],
            E.TIERS: [
                {
                    "instFamily": fam,
                    "tier": "1",
                    "minSz": "0",
                    "maxSz": "500",
                    "maxLever": "5",
                    "mmr": "0.01",
                }
            ],
            E.FEES: [{"instType": "SWAP", "feeGroup": [{"groupId": "1", "taker": "-0.0005"}]}],
            E.MARK: [{"instId": name, "instType": "SWAP", "ts": str(t), "markPx": "100"}],
            E.BOOK: [
                {
                    "ts": str(t),
                    "asks": [["100.01", "100", "0", "1"]],
                    "bids": [["99.99", "100", "0", "1"]],
                }
            ],
        },
    )


def run(side=1, lev=1, loss=60, index=0):
    args, f, quotes = sample(side, loss, index=index)
    w = x.bind(**args)
    rows = list(map(product, names))
    products, gaps = x.pool(names, rows, rows, rows, at=t - 5000, target=t, limit=6)
    assert not gaps
    account = Account(Funds(D(10000), D(10000), t), {}, [], [], read_at_ms=t)
    snaps = {s: (tape(s, lev), q) for s, q in zip(names, quotes, strict=True)}
    del snaps[names[0]]
    return preview(
        w,
        args["material"],
        f,
        t - 1000,
        account,
        {},
        now=t,
        products=products,
        snapshots=snaps,
        fees=dict.fromkeys(names, D(1)),
    )


@pytest.mark.parametrize("side,index", [(1, 0), (-1, 2)])
@pytest.mark.parametrize("lev", [1, 2, 3, 5])
def test_elastic(side, index, lev):
    out, gaps = run(side, lev, index=index)
    assert len(out) == 5 and list(gaps) == [names[0]], gaps
    assert all(
        r["side"] == side
        and r["leverage"] == lev
        and 0 < D(r["quantity"]) <= 10
        and D(r["estimatedNetBps"]) < 0
        and D(r["exitReserve"]) > 0
        for r in out
    )
    assert not run(side, lev, loss=0)[0]


@pytest.mark.parametrize(
    "field,value",
    [("scope", "live"), ("fullBudget", 1), ("budget", CASH), ("target", t + 1), ("seats", 6)],
)
def test_no_inheritance(field, value):
    args, _, _ = sample()
    args["confirmation"][field] = value
    with pytest.raises(ValueError):
        x.bind(**args)


def test_dual():
    args, _, _ = sample()
    for role in ("model", "strategy"):
        with pytest.raises(ValueError):
            x.bind(**(args | {"revoked": [args[role][1]]}))
        with pytest.raises(ValueError):
            x.bind(**(args | {role: (b"{}", args[role][1])}))
    assert not run(lev=6)[0]


def test_pool():
    a, b, c, d, e, f = names
    rows = list(map(product, names))
    demo = [
        product(b),
        product(b),
        dict(product(c), ctVal="2"),
        product(d),
        dict(product(e), lotSz="0.1"),
        product(f),
    ]
    account = [r for r in demo if r["instId"] != d]
    eligible, gaps = x.pool(names, rows, demo, account, at=t - 5000, target=t, limit=1)
    assert list(eligible) == [e] and eligible[e].lot == D(".1")
    assert set(gaps) == {a, b, c, d, f} and gaps[c] == "面值不一致"


def test_stage():
    args, _, _ = sample(adds=2)
    w = x.bind(**args)
    p = x.pool(names, *[list(map(product, names))] * 3, at=t - 2000, target=t, limit=1)[0][names[0]]
    data = {
        "previous": t - 900000,
        "pin": w.pin,
        "first": D(60),
        "added": D(30),
        "count": 1,
        "held": D(70),
        "average": D(100),
        "mark": D(120),
        "entry": D(120),
        "normal": D(112),
        "backup": D(110),
        "paid": D(2),
        "fee": D(".001"),
        "slippage": D(".1"),
        "protected": True,
        "settled": True,
    }
    assert stage_limit(w, p, Side.LONG, **data) == 30
    for change in (
        {"settled": False},
        {"previous": t},
        {"backup": D(101)},
        {"count": 2},
        {"added": D(60)},
        {"protected": False},
    ):
        with pytest.raises(ValueError):
            stage_limit(w, p, Side.LONG, **(data | change))


def test_read_faults():
    from autosali.explore_recovery import read_evidence

    times = [t]

    def quote():
        if len(times) < 3:
            raise TimeoutError()
        return "fresh"

    def advance(delay):
        times.append(times[-1] + delay)

    args = {
        "clock": lambda: times[-1],
        "wait": advance,
        "deadline": t + 500,
        "urgent": lambda: False,
    }
    assert read_evidence(quote, **args) == "fresh" and times == [t, t + 100, t + 350]
    times[:] = [t]
    assert read_evidence(quote, **(args | {"deadline": t + 300})) is None and times == [t, t + 100]
    assert read_evidence(quote, **(args | {"urgent": lambda: True})) is None and len(times) == 2


def test_delayed_ack():
    from autosali.explore_recovery import recover

    cid = "x12345"
    body = {
        "instId": names[0],
        "clOrdId": cid,
        "side": "buy",
        "ordType": "ioc",
        "sz": "1",
        "px": "100",
        "reduceOnly": False,
    }
    pending = {
        "body": body,
        "created": t,
        "version": 1,
        "ordId": "",
        "accFillSz": "0",
        "state": "intent",
        "trades": {},
        "decisionId": "d1",
        "referencePx": "100",
        "entryUntil": t + 60000,
    }
    detail = dict(
        body,
        instType="SWAP",
        posSide="net",
        tdMode="isolated",
        reduceOnly="false",
        ordId="42",
        state="canceled",
        accFillSz="0",
        uTime=str(t + 100),
    )
    calls = []
    clock = [t]

    def lookup(name, key):
        calls.append((name, key))
        if len(calls) == 1:
            raise ConnectionError()
        return (
            detail,
            [],
            Account(Funds(D(10000), D(10000), clock[-1]), {}, [], [], read_at_ms=clock[-1]),
        )

    args = {
        "other": {},
        "face": "1",
        "limit": 5,
        "clock": lambda: clock[-1],
        "wait": lambda d: clock.append(clock[-1] + d),
        "deadline": t + 500,
        "urgent": lambda: False,
    }
    book, events = recover(pending, lookup, **args)
    assert not book and len(events) == 1 and events[0]["state"] == "canceled"
    assert calls == [(names[0], cid)] * 2 and clock[-1] - t == 100
    detail["clOrdId"] = "other"
    with pytest.raises(ValueError):
        recover(pending, lookup, **args)


def test_continuous():
    from autosali.explore_report import report

    rows = []
    step = 900000
    for i, margin in enumerate([0, 30, 80, 90]):
        positions = (
            [
                {
                    "instId": names[0],
                    "mode": "isolated",
                    "margin": str(margin),
                    "leverage": 2,
                    "notional": str(margin * 2),
                    "protected": True,
                }
            ]
            if margin
            else []
        )
        rows.append(
            {
                "at": t + i * step,
                "reconciled": True,
                "equity": "100",
                "available": str(100 - margin),
                "exitReserve": "1",
                "pendingReserve": "0",
                "positions": positions,
                "fees": "0.1",
                "fundingCost": "-0.01",
                "realizedGross": "-1",
                "reason": "fixture",
            }
        )

    def check():
        raw = encode(
            {
                "source": "fixture",
                "scope": x.SCOPE,
                "budget": x.SCHEMA,
                "firstFillMs": t + step - 10,
                "rows": rows,
            }
        )
        return report(raw, sha(raw), start=t, stop=t + 4 * step, step=step)

    r = check()
    assert r["mean"] == "0.5" and r["median"] == "0.55" and r["fraction80"] == "0.5"
    assert r["elapsedMs"] == step + 10 and r["realizedNet"] == "-4.36"
    rows[2]["reconciled"] = False
    with pytest.raises(ValueError):
        check()
    rows.pop(2)
    with pytest.raises(ValueError):
        check()


def test_leverage_bounds():
    assert x.margin_ceiling(5, 2) == D(".499")
    assert x.margin_ceiling(3, 1) < D(".8")
    assert x.margin_ceiling(5, 1, 2000) == D(".2")


def test_recovered_fill_requires_exact_protection():
    from autosali.demo_session_receipts import Position
    from autosali.explore_recovery import recover

    cid = "x123"
    name = names[0]
    body = {
        "instId": name,
        "clOrdId": cid,
        "side": "buy",
        "ordType": "ioc",
        "sz": "2",
        "px": "100",
        "reduceOnly": False,
        "attachAlgoOrds": [{"slTriggerPx": "98"}],
    }
    pending = {
        "body": body,
        "created": t,
        "version": 1,
        "ordId": "",
        "accFillSz": "0",
        "state": "intent",
        "normal": "99",
        "trades": {},
        "decisionId": "d1",
        "referencePx": "100",
        "entryUntil": t + 60000,
        "exitAt": t + 900000,
        "reserve": {"normal": "3", "backup": "5", "notional": "200", "margin": "201"},
    }
    detail = dict(
        body,
        instType="SWAP",
        posSide="net",
        tdMode="isolated",
        reduceOnly="false",
        ordId="42",
        state="canceled",
        accFillSz="1",
        uTime=str(t + 100),
    )
    fill = dict(
        detail,
        tradeId="51",
        fillTime=str(t + 50),
        fillSz="1",
        fillPx="100",
        fee="-0.05",
        feeCcy="USDT",
    )
    stop = {
        "instType": "SWAP",
        "instId": name,
        "algoId": "45",
        "algoClOrdId": cid,
        "state": "live",
        "tdMode": "isolated",
        "posSide": "net",
        "ordType": "conditional",
        "slTriggerPxType": "mark",
        "slOrdPx": "-1",
        "reduceOnly": "true",
        "side": "sell",
        "slTriggerPx": "98",
        "sz": "1",
    }
    pos = Position(D(1), D(100), D(100), D(0), t + 100, None, None, None, D(100))
    account = Account(Funds(D(10000), D(9800), t + 100), {name: pos}, [], [], read_at_ms=t + 100)
    clock = [t + 100]
    calls = []

    def lookup(symbol, key):
        calls.append((symbol, key))
        return detail, [fill] if len(calls) > 1 else [], account

    args = {
        "other": {},
        "face": "1",
        "limit": 5,
        "clock": lambda: clock[-1],
        "wait": lambda d: clock.append(clock[-1] + d),
        "deadline": t + 500,
        "urgent": lambda: False,
    }
    with pytest.raises(ValueError):
        recover(pending, lookup, **args)
    account.stops.append(stop)
    book, events = recover(pending, lookup, **args)
    assert book[name]["holding"]["net"] == "1" and events[-1]["fee"] == "-0.05"
    assert calls == [(name, cid)] * 3
    stop["sz"] = "2"
    with pytest.raises(ValueError):
        recover(pending, lookup, **args)


def test_single_market_backup():
    from autosali.explore_recovery import read_evidence

    clock = [t]

    def offline():
        raise ConnectionError()

    result = read_evidence(
        offline,
        clock=lambda: clock[-1],
        wait=lambda d: clock.append(clock[-1] + d),
        deadline=t + 500,
        urgent=lambda: False,
        backup=lambda: tape(names[1], 2),
    )
    assert result.symbol == names[1] and clock[-1] == t + 350


def test_other_symbol_first():
    from autosali.explore_recovery import quotes

    now = [t]
    _, _, qs = sample()
    order = []

    def primary(name):
        order.append((name, now[-1]))
        if name != names[2]:
            raise TimeoutError()
        return tape(name, 2), qs[2]

    def backup(name):
        if name == names[0]:
            raise ConnectionError()
        return tape(name, 2), qs[1]

    ready, gaps = quotes(
        names[:3],
        primary,
        backup,
        clock=lambda: now[-1],
        wait=lambda d: now.append(now[-1] + d),
        deadline=t + 1000,
        urgent=lambda: False,
    )
    assert order[:3] == [(k, t) for k in names[:3]]
    assert gaps == {names[0]} and set(ready) == set(names[1:3]) and now[-1] == t + 350


def test_new_model_rebind():
    from autosali.updates.payload import decode

    args, _, _ = sample()
    before = x.bind(**args)
    new = sha(b"another model")
    mat = args["material"]
    mat.digest = sha(b"new manifest")
    mat.entries[1]["artifactSha256"] = new
    mat.binding.digests = (mat.binding.digests[0], new, *mat.binding.digests[2:])
    args["grants"]["entries"][0].update(manifest=mat.digest, model=new)
    mod = resolve(mat, args["registry"], args["grants"], t)[before.module.key]
    args["choice"] = mod.frozen(CASH)
    with pytest.raises(ValueError):
        x.bind(**args)
    raw = encode(decode(args["model"][0]) | {"parent": mod.grant})
    args["model"] = raw, sha(raw)
    args["confirmation"]["modelPin"] = sha(raw)
    after = x.bind(**args)
    assert after.model == new and after.pin != before.pin and after.module.key == before.module.key
