"""核对离线策略声明和有序证明。输入均为数据，不导入提供方代码。"""

import re
from dataclasses import dataclass
from decimal import Decimal as D
from decimal import localcontext

from autosali.abi.forecast_group import REVIEW
from autosali.abi.pair_review import Limits
from autosali.risk.sizing import TOTAL_BACKUP, TOTAL_NORMAL
from autosali.strategies.modules import valid_levels
from autosali.updates.payload import decode, fields, require, trusted

from .offline_sizing import (
    INVALID,
    VERSION,
    Budget,
    Capability,
    Evidence,
    Snapshot,
    ceiling,
    negotiate,
)

_FIXED = {
    "capability": VERSION,
    "scope": "offline",
    "leverageMode": "observe-only",
    "maxAdds": 0,
    "stepMs": REVIEW.step,
    "historyClosedMinutes": 61,
    "riskEstimator": "adverse-quantile-vol-positive-correlation.v1",
    "minLotPolicy": "reject",
    "pendingPolicy": "retain-reservation-block-new",
    "repricePolicy": "shrink-only",
    "execution": False,
}
_BPS = ("referenceShareBps", "maxSymbolBps", "maxGrossBps", "entryRiskBps", "netDeficitBps")
_AMOUNTS = (
    "held",
    "reserved",
    "meanBps",
    "inputCapacity",
    "equity",
    "lotNotional",
    "capacity",
    "tailBps",
    "volStressBps",
    "correlationFactor",
    "riskBps",
    "netBps",
    "firstCostBps",
    "costBps",
)
_INTS = (
    "targetMs",
    "direction",
    "plannedLots",
    "minLots",
    "finalLots",
    "actualLeverage",
    "quoteAtMs",
)


def declaration(raw, pin, *, module, first, until, max_age_ms):
    """有效期、报价时效与原件摘要由隔离调用方提供，不能从策略输出推断。"""
    require(type(raw) is bytes and 0 < len(raw) <= 8192, INVALID)
    trusted(raw, pin)
    d = decode(raw)
    fields(d, *_FIXED, *_BPS, "moduleSha256", "existingIsolatedLeverage", "maxSeats")
    levels = d["existingIsolatedLeverage"]
    require(
        all(type(d[k]) is type(v) and d[k] == v for k, v in _FIXED.items())
        and type(module) is str
        and re.fullmatch("[0-9a-f]{64}", module)
        and d["moduleSha256"] == module
        and valid_levels(levels)
        and all(type(d[k]) is int and int(k != "netDeficitBps") <= d[k] <= 10000 for k in _BPS),
        INVALID,
    )
    limits = Limits(d["maxSeats"], d["maxSymbolBps"], d["maxGrossBps"], max_age_ms, d["stepMs"])
    b = Budget(limits, tuple(levels), d["entryRiskBps"], d["netDeficitBps"])
    return Capability(VERSION, "strategy", pin, first, until, b), d["referenceShareBps"]


@dataclass(frozen=True)
class Plan:
    evidence: Evidence
    first: Snapshot
    latest: Snapshot
    history_pin: str
    plan_pin: str


def _decimal(text):
    require(
        type(text) is str
        and len(text) <= 64
        and re.fullmatch(r"-?[0-9]+([.][0-9]+)?([eE][-+]?[0-9]{1,3})?", text),
        INVALID,
    )
    n = D(text)
    require(n.adjusted() < 24 and n.as_tuple().exponent >= -24, INVALID)
    return n


def verify_batch(
    raw,
    *,
    module,
    model,
    user,
    consent_pin,
    revoked,
    journal,
    plans,
    proofs,
    pin,
    first,
    until,
    max_age_ms,
):
    """按宿主冻结顺序逐笔扣减；不发布部分结果、不产生委托或修改账本。"""
    strategy, reference = declaration(
        raw, pin, module=module, first=first, until=until, max_age_ms=max_age_ms
    )
    w = negotiate(model, strategy, user, consent_pin=consent_pin, revoked=revoked)
    require(
        module not in revoked
        and type(plans) is tuple
        and type(proofs) is tuple
        and 0 < len(proofs) == len(plans) <= w.budget.limits.seats - len(journal.positions),
        INVALID,
    )
    seen = set()
    reserved = normal = backup = D(0)
    with localcontext() as ctx:
        ctx.prec = 192
        for p, r in zip(plans, proofs, strict=True):
            fields(
                r,
                *_INTS,
                *_AMOUNTS,
                "abilitySha256",
                "moduleSha256",
                "symbol",
                "journalSha256",
                "historySha256",
                "pending",
            )
            require(
                type(p) is Plan
                and all(type(r[k]) is int for k in _INTS)
                and r["pending"] is False
                and r["abilitySha256"] == pin
                and r["moduleSha256"] == module
                and r["historySha256"] == p.history_pin
                and type(p.history_pin) is str
                and re.fullmatch("[0-9a-f]{64}", p.history_pin)
                and p.history_pin not in revoked,
                INVALID,
            )
            e, a, z = p.evidence, p.first, p.latest
            args = (model, strategy, user, journal, e, a)
            auth = {"consent_pin": consent_pin, "revoked": revoked, "plan_pin": p.plan_pin}
            initial = ceiling(*args, **auth)
            final = ceiling(*args, **auth, reprice=z)
            q = z.quote
            x = {k: _decimal(r[k]) for k in _AMOUNTS}
            own = r["finalLots"] * q.lot
            lot = q.side(e.side)[2] * q.lot
            value = own * q.side(e.side)[2]
            eq = z.account.equity
            held = sum((v.notional for _, v in z.held), D(0))
            risk = max(e.tail_bps, e.volatility_bps) * e.correlation_factor
            net = e.edge_bps - max(a.cost_bps, z.cost_bps)
            left = eq * w.budget.limits.gross_bps / 10000 - held - reserved
            cap = min(z.capacity, eq * min(e.symbol_bps, w.budget.limits.leg_bps) / 10000, left)
            require(
                e.symbol not in seen
                and r["symbol"] == e.symbol
                and r["direction"] == e.side
                and e.reference_bps == reference
                and r["journalSha256"] == e.journal_pin
                and r["targetMs"] == e.target
                and r["quoteAtMs"] == q.at_ms
                and r["actualLeverage"] == z.existing
                and r["minLots"] * q.lot == q.minimum
                and r["minLots"] <= r["finalLots"] <= r["plannedLots"]
                and r["plannedLots"] * q.lot <= initial
                and own <= final
                and x["equity"] == eq
                and x["held"] == held
                and x["reserved"] == reserved
                and x["meanBps"] == e.edge_bps * e.side
                and x["tailBps"] == e.tail_bps
                and x["correlationFactor"] == e.correlation_factor
                and x["volStressBps"] == e.volatility_bps
                and x["firstCostBps"] == a.cost_bps
                and x["costBps"] == max(a.cost_bps, z.cost_bps)
                and x["netBps"] == net
                and x["inputCapacity"] == a.capacity
                and x["lotNotional"] == lot
                and value <= x["capacity"] <= cap
                and value <= r["plannedLots"] * q.lot * a.quote.side(e.side)[2]
                and abs(x["riskBps"] - risk) <= D("1e-12")
                and value * (max(risk, x["riskBps"]) + max(D(0), -net))
                <= eq * w.budget.entry_risk_bps,
                INVALID,
            )
            normal += value * e.normal_bps / 10000
            backup += value * e.backup_bps / 10000
            reserved += value
            require(
                reserved <= z.account.available
                and normal + sum(v.normal for _, v in z.held) <= eq * TOTAL_NORMAL
                and backup + sum(v.backup for _, v in z.held) <= eq * TOTAL_BACKUP,
                INVALID,
            )
            seen.add(e.symbol)
    return reserved
