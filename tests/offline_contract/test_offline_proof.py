"""独立协议验证。外部联合向量仅从显式指定的目录读取固定摘要的 JSON。"""

import os
from dataclasses import asdict, replace
from decimal import Decimal as D
from pathlib import Path

import pytest

from autosali.settings import Rejected
from autosali.strategies.contract import encode
from autosali.updates.payload import decode, sha, trusted

from . import offline_proof as proof
from .offline_sizing import plan_digest
from .test_offline_sizing import E, F, I, J, M, Q, T, U

MODULE = "e" * 64
HISTORY = "2" * 64
DECLARATION = proof._FIXED | {
    "moduleSha256": MODULE,
    "referenceShareBps": 300,
    "maxSymbolBps": 450,
    "maxGrossBps": 1800,
    "entryRiskBps": 3,
    "netDeficitBps": 50,
    "existingIsolatedLeverage": [1, 3],
    "maxSeats": 4,
}
EXAMPLE = encode(DECLARATION)
META = {"first": T, "until": T + 1800000, "max_age_ms": 5000}


def context(raw=EXAMPLE, module=MODULE):
    strategy, _ = proof.declaration(raw, sha(raw), module=module, **META)
    user = replace(U, strategy_pin=strategy.digest())
    return {
        **META,
        "raw": raw,
        "module": module,
        "pin": sha(raw),
        "model": M,
        "user": user,
        "consent_pin": sha(encode(asdict(user))),
        "revoked": frozenset(),
        "journal": J,
    }


def example():
    ctx = context()
    e = replace(E, window_pin=ctx["consent_pin"], reference_bps=300)
    plan = proof.Plan(e, F, F, HISTORY, plan_digest(e, F))
    row = {
        "abilitySha256": sha(EXAMPLE),
        "moduleSha256": MODULE,
        "targetMs": T,
        "symbol": Q.symbol,
        "direction": 1,
        "journalSha256": sha(J.checkpoint()),
        "historySha256": HISTORY,
        "pending": False,
        "held": "0",
        "reserved": "0",
        "meanBps": "20",
        "inputCapacity": "5000",
        "equity": "10000",
        "lotNotional": "10.007",
        "plannedLots": 40,
        "minLots": 1,
        "finalLots": 39,
        "capacity": "450",
        "tailBps": "55",
        "volStressBps": "50",
        "correlationFactor": "1",
        "riskBps": "55",
        "netBps": "0",
        "firstCostBps": "20",
        "costBps": "20",
        "actualLeverage": 1,
        "quoteAtMs": T,
    }
    return ctx, plan, row


def test_proof():
    ctx, p, r = example()
    assert proof.verify_batch(**ctx, plans=(p,), proofs=(r,)) == D("390.273")
    for key in r:
        with pytest.raises(Rejected):
            proof.verify_batch(
                **ctx, plans=(p,), proofs=({k: v for k, v in r.items() if k != key},)
            )
    for key, value in {
        "extra": 1,
        "direction": True,
        "pending": True,
        "targetMs": T + 900000,
        "reserved": "1",
        "held": "1",
        "historySha256": "1" * 64,
        "journalSha256": "1" * 64,
        "actualLeverage": 3,
        "equity": "9999",
        "costBps": "19",
        "riskBps": "54",
        "correlationFactor": "0.1",
        "netBps": "1",
        "capacity": "451",
        "minLots": 2,
        "finalLots": 41,
        "plannedLots": 50,
        "lotNotional": "NaN",
    }.items():
        with pytest.raises(Rejected):
            proof.verify_batch(**ctx, plans=(p,), proofs=(r | {key: value},))
    with pytest.raises(Rejected):
        proof.verify_batch(**ctx, plans=(p, p), proofs=(r, r | {"reserved": "390.273"}))


def test_declaration():
    for k in DECLARATION:
        with pytest.raises(Rejected):
            context(encode({x: v for x, v in DECLARATION.items() if x != k}))
    for patch in [
        {"execution": True},
        {"execution": 0},
        {"scope": "okx-demo"},
        {"extra": 1},
        {"maxAdds": 1},
        {"entryRiskBps": True},
        {"existingIsolatedLeverage": [1, 4]},
        {"minLotPolicy": "force"},
    ]:
        with pytest.raises(Rejected):
            context(encode(DECLARATION | patch))
    with pytest.raises(Rejected):
        proof.declaration(EXAMPLE + b" ", sha(EXAMPLE), module=MODULE, **META)


@pytest.mark.skipif(
    not os.environ.get("OFFLINE_RISK_JSON"), reason="仅显式提供固定版本的离线向量时运行"
)
def test_pinned_json():
    root = Path(os.environ["OFFLINE_RISK_JSON"])

    def read(name, pin):
        raw = (root / name).read_bytes()
        trusted(raw, pin)
        return raw

    raw = read(
        "risk-budget.v1.json", "f222f1f2d050cb462bb25f0f6b1a88ee24a7c8b996968fa8c03228f7a7a1a659"
    )
    schema = decode(
        read(
            "risk-budget.v1.schema.json",
            "6d394715933f5e10533e0bf31aef9ba958f28f50576eb05f62057e03ad1bb559",
        )
    )
    evidence = decode(
        read(
            "evidence.v1.schema.json",
            "2b356f4cbbcfc2db1b8e8172fc2c9f886d68df3672d9590974a7536a8a8d8de4",
        )
    )
    rows = decode(
        read("example.json", "7f085b09eaeb9f1fb13b88c763aedac1a3546d6e6b4f3503694edba84f542341")
    )
    for spec, keys in ((schema, DECLARATION), (evidence, example()[2])):
        assert set(spec["required"]) == set(spec["properties"]) == set(keys)
        assert spec["additionalProperties"] is False
    for k, v in proof._FIXED.items():
        assert schema["properties"][k]["const"] == v
    ctx = context(raw, decode(raw)["moduleSha256"])
    totals = {}
    control = {}
    for row in rows:
        assert row["authorized"] is False and row["scope"] == "offline"
        batch = tuple(x["proof"] for x in row["trace"].values() if "proof" in x)
        if not batch:
            control[row["actualFixtureLevel"]] = D(row["markNotional"])
            assert D(row["markNotional"]) <= I.equity * D(".04")
            continue
        plans = []
        level = row["actualFixtureLevel"]
        names = frozenset(row["trace"])
        held = D(0)
        reference = I.equity * decode(raw)["referenceShareBps"] / 10000
        for r in batch:
            # 固定样例为同向、同历史，正相关为 1。独立核对逐笔占用与折扣。
            assert D(r["reserved"]) == held
            assert abs(D(r["correlationFactor"]) - (1 + held / reference).sqrt()) < D("1e-12")
            held += D(r["lotNotional"]) * r["finalLots"]
            q = replace(
                Q,
                symbol=r["symbol"],
                lot=D(".01"),
                minimum=D(".01"),
                bid_units=D(100),
                ask_units=D(100),
            )
            snap = replace(
                F, quote=q, account=replace(I, tradable=names), existing=level, cost_bps=D("29.757")
            )
            e = replace(
                E,
                window_pin=ctx["consent_pin"],
                symbol=q.symbol,
                edge_bps=D(3),
                volatility_bps=D(r["volStressBps"]),
                correlation_factor=D(r["correlationFactor"]),
            )
            plans.append(proof.Plan(e, snap, snap, r["historySha256"], plan_digest(e, snap)))
        reserved = proof.verify_batch(**ctx, plans=tuple(plans), proofs=batch)
        assert len(batch) == row["pending"] == 5 and held == reserved
        with pytest.raises(Rejected):
            proof.verify_batch(**ctx, plans=tuple(plans), proofs=batch[::-1])
        altered = (*batch[:-1], batch[-1] | {"reserved": "0"})
        with pytest.raises(Rejected):
            proof.verify_batch(**ctx, plans=tuple(plans), proofs=altered)
        assert sum(r["finalLots"] for r in batch) == D(row["markNotional"])
        totals[level] = reserved
        print(level, len(batch), row["markNotional"], reserved)
    assert set(control) == {1, 2, 3} and len(set(control.values())) == 1
    assert set(totals) == {1, 2, 3} and len(set(totals.values())) == 1
