"""固定 89a8b0b 的输入，独立重建两次盘口、库存和分钟证据。"""

import json
import os
from dataclasses import asdict, replace
from decimal import ROUND_CEILING
from decimal import Decimal as D
from pathlib import Path

import pytest

from autosali.abi.pair_review import Inventory, Journal, Quote
from autosali.flow_directional import _execution_cost
from autosali.risk.portfolio import Exposure
from autosali.settings import Rejected
from autosali.strategies.contract import encode, sha
from autosali.updates.payload import trusted

from .history_input import factor, history
from .offline_proof import Plan, declaration, verify_batch
from .offline_sizing import Consent, Evidence, Snapshot, ceiling, plan_digest

PIN = "369881a1cafadc9518d15b24d1aa4aa5898b9a7d309c7cd0ffb67868f5fb3f9d"
ABILITY = "f222f1f2d050cb462bb25f0f6b1a88ee24a7c8b996968fa8c03228f7a7a1a659"
MODULE = "d563c1c9e13a6a5758b4219453b4036b6da399ef0e80346e61e2263612eef80c"


def check(v, raw):
    x = v["input"]
    trusted(encode(x), v["inputSha256"])
    t = x["targetMs"]
    j = Journal.restore(encode(x["journal"]).rstrip(), x["journalSha256"])
    meta = {"module": MODULE, "first": t, "until": t + 1800000, "max_age_ms": 5000}
    s, ref = declaration(raw, ABILITY, **meta)
    m = replace(s, role="model", parent=sha(b"context-model-only"))
    u = Consent(m.digest(), s.digest(), t, s.budget)
    auth = {"consent_pin": sha(encode(asdict(u))), "revoked": frozenset()}
    data = x["samples"]
    stats = {k: history(t, r["history"]) for k, r in data.items()}

    def inventory(key):
        a = x[key]
        for field in ("positions", "protected"):
            assert a[field] == x["journal"]["positions"]
        return Inventory(
            j.positions,
            j.positions,
            frozenset(a["tradable"]),
            D(a["equity"]),
            D(a["available"]),
            a["at_ms"],
            a["isolated"],
            a["reconciled"],
            a["risk_known"],
        )

    first, last = inventory("firstAccount"), inventory("latestAccount")
    held = []
    peers = []
    for leg in j.positions:
        k = leg.symbol
        q = x["latestQuotes"][k]
        value = abs(leg.units) * D(q["face"]) * max(D(q["mark"]), D(data[k]["entry"]))
        held.append(
            (
                k,
                Exposure(
                    value * D(".014"),
                    value * D(".024"),
                    value,
                    (value / data[k]["existing"]).quantize(D("1e-8"), rounding=ROUND_CEILING),
                ),
            )
        )
        peers.append((stats[k][2] * (1 if leg.units > 0 else -1), value))
    plans = []
    for k in sorted(
        set(data) - {p.symbol for p in j.positions}, key=lambda key: (stats[key][1], key)
    ):
        r = data[k]
        side = 1 if D(r["mean"]) > 0 else -1
        assert (D(r["probability"]) - D(".5")) * side > 0 and r["target"] == t
        tail = -D(r["q05"]) if side > 0 else D(r["q95"])
        ongoing = D(r["funding"]) + tail * max(D(r["exit_risk"]), D(r["tail_any"]))

        def snapshot(a, d, k=k, ongoing=ongoing, side=side, r=r):
            q = Quote(
                **{key: val if key in ("at_ms", "symbol") else D(val) for key, val in d.items()}
            )
            assert q.symbol == k and q.at_ms == a.at_ms
            cost = _execution_cost(
                ongoing,
                q.fee_bps,
                (q.ask - q.bid) * 10000 / q.mark,
                q.slippage_bps,
                side,
                q.side(side)[0],
                q.mark,
            )
            return Snapshot(
                a.at_ms,
                a,
                q,
                r["existing"],
                cost,
                min(map(D, [r["q15"], *r["capacities"]])),
                tuple(held),
            )

        a = snapshot(first, r["quote"])
        b = snapshot(last, x["latestQuotes"][k])
        pin, vol, returns = stats[k]
        corr = factor(side * returns, peers, last.equity * ref / 10000)
        e = Evidence(
            auth["consent_pin"],
            sha(j.checkpoint()),
            t,
            k,
            side,
            ref,
            s.budget.limits.leg_bps,
            min(a.quote.ask_units, a.quote.bid_units),
            abs(D(r["mean"])),
            tail,
            vol,
            corr,
            D(140),
            D(240),
        )
        p = Plan(e, a, b, pin, plan_digest(e, a))

        def limit(z=None, e=e, a=a, p=p):
            return ceiling(m, s, u, j, e, a, **auth, plan_pin=p.plan_pin, reprice=z)

        if j.pending:
            with pytest.raises(Rejected):
                limit(b)
            assert not v["proofs"]
            return 0
        if not v["proofs"]:
            assert limit() == limit(b) == 0
            return 0
        proof = v["proofs"][len(plans)]
        assert proof["symbol"] == k
        peers.append((returns * side, b.quote.lot * proof["finalLots"] * b.quote.side(side)[2]))
        plans.append(p)
    reserved = verify_batch(
        raw,
        **meta,
        **auth,
        model=m,
        user=u,
        journal=j,
        plans=tuple(plans),
        proofs=tuple(v["proofs"]),
        pin=ABILITY,
    )
    print(v["name"], len(plans), reserved)
    return len(plans)


def test_vectors():
    pytest.importorskip("numpy")
    if not os.getenv("AUTOSALI_VECTOR_DIR"):
        pytest.skip("需指定私有联合样例目录")
    path = Path(os.environ["AUTOSALI_VECTOR_DIR"])
    raw = (path / "vectors.json").read_bytes()
    trusted(raw, PIN)
    v = json.loads(raw)
    assert v["execution"] is False and v["scope"] == "offline"
    assert (
        sum(check(row, (path / "risk-budget.v1.json").read_bytes()) for row in v["vectors"]) == 19
    )
