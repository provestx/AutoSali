"""只读闸门的合成来源。sample 仅供测试，严禁从现场待验报文反算可信锚。"""

from dataclasses import replace

import pytest

from autosali.abi import local_risk as risk
from autosali.settings import Rejected
from autosali.strategies.contract import encode
from autosali.updates.payload import sha

T = 1798761600000
NOW = T - 4900
PIN = sha(b"synthetic input")
A, B = "BTC-USDT-SWAP", "ETH-USDT-SWAP"


def policy(drift=500, tail=1500):
    return encode(
        {
            "schema": "autosali.drift-policy.v1",
            "maxAgeMs": 5000,
            "maxDriftBps": drift,
            "maxRiskBps": tail,
        }
    )


def _records(t):
    rosters, rows = [], []
    for i in range(96):
        stamp = t - (1560 - 15 * i) * 60000
        rosters.append({"targetMs": stamp, "members": [A, B], "excluded": {}})
        rows.append(
            {
                "targetMs": stamp,
                "receivedMs": stamp + 120 * 60000,
                "forecast": {s: {"p": 0.5, "q05": -2, "q95": 2} for s in (A, B)},
                "labels": {
                    s: {k: y for k in ("15", "30", "60", "120")} for s, y in ((A, -1), (B, 1))
                },
            }
        )
    return rosters, rows


def _source(rosters, rows, proofs=None, *, t=T, pin=PIN, rule=None, observed=NOW):
    r, d = encode(rosters), encode(rows)
    proof = None if proofs is None else encode(proofs)
    anchors = risk.Anchors(
        t,
        pin,
        observed,
        0,
        sha(rule or policy()),
        sha(r),
        sha(d),
        None if proof is None else sha(proof),
    )
    return risk.Receipts(
        lambda *_: anchors, lambda *_: r, lambda *_: d, None if proof is None else lambda *_: proof
    )


def sample(target_ms, input_sha256, policy_raw, *, observed_ms=None):
    """96 个双币格，漂移和尾险均为零，默认按 T−4900ms 的测试时钟准备。"""
    return _source(
        *_records(target_ms),
        t=target_ms,
        pin=input_sha256,
        rule=policy_raw,
        observed=target_ms - 4900 if observed_ms is None else observed_ms,
    )


def _check(source, rule=None, clock=lambda: (NOW, 0)):
    return risk.check(
        target_ms=T, input_sha256=PIN, policy_raw=rule or policy(), clock=clock, receipts=source
    )


def _gap():
    r, d = _records(T)
    for row in d:
        for name in (A, B):
            row["forecast"][name]["p"] = 0.05
            row["labels"][name]["15"] = -1
    d[0]["labels"][B]["120"] = None
    missing = {B: {"reason": "missing-label", "periods": ["120"]}}
    r[0]["excluded"] = missing
    proof = [{"targetMs": d[0]["targetMs"], "receivedMs": d[0]["receivedMs"], "excluded": missing}]
    return r, d, proof


def test_exact_reference_limits_and_synthetic_sample():
    zero = policy(0, 0)
    result = _check(sample(T, PIN, zero), zero)
    assert result.samples == result.original == result.evaluable == 192 and result.excluded == 0
    assert result.drift_bps == result.risk_bps == result.uncertainty_ms == 0
    assert result.observed_ms == NOW and not result.trading_authority
    r, d, p = _gap()
    answer = _check(_source(r, d, p))
    assert answer.excluded == 1 and answer.samples == 191
    assert answer.drift_bps == answer.subset_drift_bps == 500
    assert answer.subset_risk_bps == 0 and answer.risk_bps == 53
    tight = policy(tail=52)
    with pytest.raises(Rejected, match="E_GATE_RISK"):
        _check(_source(r, d, p, rule=tight), tight)


@pytest.mark.parametrize("p,eps", [(1, 0), (0, 0.0001)])
def test_full_bounds_and_subset_must_both_pass(p, eps):
    r, d, proof = _gap()
    d[0]["forecast"][B]["p"] = p
    for row in d:
        row["forecast"][A]["p"] = 0.05 + eps
    with pytest.raises(Rejected, match="E_GATE_DRIFT"):
        _check(_source(r, d, proof))


@pytest.mark.parametrize(
    "bad",
    [
        "unanchored",
        "no-record",
        "wrong",
        "too-early",
        "too-late",
        "duplicate",
        "complete",
        "missing",
        "all",
        "key",
        "shift",
        "short",
        "premature",
        "future",
        "bool",
        "unknown",
        "inverted",
    ],
)
def test_no_invented_observations_or_selective_deletion(bad):
    r, d, p = _gap()
    if bad == "unanchored":
        p = None
    if bad == "no-record":
        p = []
    if bad == "wrong":
        p[0]["excluded"] = {B: {"reason": "missing-label", "periods": ["60"]}}
    if bad == "too-early":
        p[0]["receivedMs"] -= 1
    if bad == "too-late":
        p[0]["receivedMs"] = T
    if bad == "duplicate":
        p *= 2
    if bad == "complete":
        d[0]["labels"][B]["120"] = 1
    if bad == "missing":
        del d[0]["labels"][B]["120"]
    if bad == "all":
        d[0]["labels"][A]["120"] = None
        r[0]["excluded"][A] = r[0]["excluded"][B]
    if bad == "key":
        del d[0]["forecast"][A]
    if bad == "shift":
        d[1] = d[2]
    if bad == "short":
        r, d = r[:92], d[:92]
    if bad == "premature":
        d[1]["receivedMs"] -= 1
    if bad == "future":
        d[-1]["receivedMs"] = NOW + 1
    if bad == "bool":
        d[0]["labels"][B]["60"] = True
    if bad == "unknown":
        d[0]["riskBps"] = 0
    if bad == "inverted":
        d[1]["forecast"][A]["q05"] = 3
    with pytest.raises(Rejected, match="E_GATE_"):
        _check(_source(r, d, p))


def test_separate_anchors_cannot_be_replaced_by_a_consistent_self_report():
    src = sample(T, PIN, policy())
    modified = _source(*_gap())
    for forged in (
        replace(modified, anchors=src.anchors),
        replace(modified, exclusions=None),
        replace(src, rows=modified.rows),
        replace(src, roster=modified.roster),
        sample(T, sha(b"another input"), policy()),
        sample(T - risk.STEP, PIN, policy()),
        sample(T, PIN, policy(10000, 10000)),
        {"driftBps": 0, "riskBps": 0},
    ):
        with pytest.raises(Rejected, match="E_GATE_"):
            _check(forged)
    reads = iter((src.anchors(T, PIN), modified.anchors(T, PIN)))
    with pytest.raises(Rejected, match="E_GATE_BINDING"):
        _check(replace(src, anchors=lambda *_: next(reads)))


@pytest.mark.parametrize(
    "readings",
    [
        [None],
        [{NOW: 1, 0: 2}],
        [(T - 5000, 1)],
        [(NOW, None)],
        [(NOW, True)],
        [(NOW, 0), (NOW, 1)],
        [(NOW, 0), (T - 1, 1)],
        [(NOW + 1, 0), (NOW, 0)],
        [(NOW, 0)],
        [(NOW, 0), (T, 0)],
    ],
)
def test_clock_missing_uncertain_backwards_or_late(readings):
    clock = iter(readings)
    with pytest.raises(Rejected, match="E_GATE_CLOCK"):
        _check(sample(T, PIN, policy()), clock=lambda: next(clock))


def test_observation_and_final_exchange_clock_are_independent():
    src = sample(T, PIN, policy())
    a = replace(src.anchors(T, PIN), uncertainty_ms=3)
    src = replace(src, anchors=lambda *_: a)
    readings = iter(((NOW, 1), (NOW + 10, 7)))
    result = _check(src, clock=lambda: next(readings))
    assert (result.observed_ms, result.uncertainty_ms) == (NOW, 3)
    assert (result.checked_ms, result.clock_uncertainty_ms) == (NOW + 10, 7)
    with pytest.raises(Rejected, match="E_GATE_CLOCK"):
        _check(src, clock=lambda: (NOW + 10, 8))


def test_input_precision_survives_json_decode():
    src = _source(*_gap())
    raw = src.rows(T, PIN).replace(b'"p":0.05', b'"p":0.0500000000000000000001', 1)
    anchor = replace(src.anchors(T, PIN), receipt_sha256=sha(raw))
    with pytest.raises(Rejected, match="E_GATE_DRIFT"):
        _check(replace(src, anchors=lambda *_: anchor, rows=lambda *_: raw))


def test_blocked_reader_cannot_reuse_a_frozen_clock(monkeypatch):
    times = iter((1, 4_900_000_001))
    monkeypatch.setattr(risk, "monotonic_ns", lambda: next(times))
    with pytest.raises(Rejected, match="E_GATE_STALE"):
        _check(sample(T, PIN, policy()))


def test_stale_or_untrusted_time_and_source_redaction():
    src = sample(T, PIN, policy())
    with pytest.raises(Rejected, match="E_GATE_STALE"):
        _check(sample(T, PIN, policy(), observed_ms=T - 5001))
    a = src.anchors(T, PIN)
    with pytest.raises(Rejected):
        _check(replace(src, anchors=lambda *_: replace(a, uncertainty_ms=None)))

    def unavailable(*_):
        raise OSError("private marker")

    with pytest.raises(Rejected, match="E_GATE_SIGNAL") as fault:
        _check(replace(src, rows=unavailable))
    assert "private marker" not in str(fault.value)
