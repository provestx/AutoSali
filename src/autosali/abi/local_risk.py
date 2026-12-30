"""宿主本地只读风险复核。结果只描述指定输入，不产生签名、授权、订单或持仓动作。

Receipts 必须由宿主从受信来源装配，禁止从待评包、请求参数或同一份自报记录
生成锚。摘要只保证字节对应，不能把任意调用方变成可信来源。每次消费须重新检查。
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, DecimalException
from fractions import Fraction
from math import ceil
from time import monotonic_ns

from autosali.settings import Rejected
from autosali.strategies.contract import encode
from autosali.updates.payload import fields, require, sha, unique

from .market_input import ISSUE, MINUTE

COUNT = 96
STEP = 15 * MINUTE
PERIODS = ("15", "30", "60", "120")
LIMIT = 16 * 1024**2


@dataclass(frozen=True, slots=True)
class Anchors:
    """已核目标、整组输入、观测时钟、策略和各份证据的独立快照。"""

    target_ms: int
    input_sha256: str
    observed_ms: int
    uncertainty_ms: int
    policy_sha256: str
    roster_sha256: str
    receipt_sha256: str
    exclusion_sha256: str | None = None
    history_slots: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class Receipts:
    """各回调均按 (target_ms, input_sha256) 取同一快照。缺少独立排除表时只接受全量。

    roster、rows 字段沿用 research/issuance/window.py。receivedMs 是该格四期
    记录收齐的时间上界。exclusions 由独立缺标核查端提供，仅列出有缺失的格，
    每格记录 targetMs、receivedMs、excluded，排除证据须晚于或同时于该格实收。
    """

    anchors: Callable[[int, str], Anchors]
    roster: Callable[[int, str], bytes]
    rows: Callable[[int, str], bytes]
    exclusions: Callable[[int, str], bytes] | None = None


@dataclass(frozen=True, slots=True)
class Result:
    """observed 是凭据记录的观测时刻，checked 是核验完成时的校准钟读数。"""

    anchors: Anchors
    observed_ms: int
    uncertainty_ms: int
    checked_ms: int
    clock_uncertainty_ms: int
    original: int
    excluded: int
    drift_bps: int
    risk_bps: int
    subset_drift_bps: int
    subset_risk_bps: int

    @property
    def evaluable(self):
        return self.original - self.excluded

    @property
    def samples(self):
        return self.evaluable

    @property
    def trading_authority(self):
        return False


def _source(fn, key):
    try:
        return fn(*key)
    except Exception:  # noqa: BLE001 - 外部异常可能带有主机路径或敏感上下文。
        raise Rejected("E_GATE_SIGNAL 无法取得独立名单、实收或核查凭据") from None


def _anchor(receipts, key):
    a = _source(receipts.anchors, key)
    require(
        type(a) is Anchors
        and type(a.target_ms) is int
        and type(a.input_sha256) is str
        and (a.target_ms, a.input_sha256) == key
        and type(a.observed_ms) is type(a.uncertainty_ms) is int
        and 0 <= a.uncertainty_ms <= 1001
        and type(a.policy_sha256) is type(a.roster_sha256) is type(a.receipt_sha256) is str
        and (a.exclusion_sha256 is None or type(a.exclusion_sha256) is str),
        "E_GATE_BINDING 独立锚的时钟、目标或输入摘要不符",
    )
    return a


def _clock(read, target):
    try:
        reading = read()
    except Exception:  # noqa: BLE001
        raise Rejected("E_GATE_CLOCK 校准时钟不可用") from None
    require(type(reading) is tuple and len(reading) == 2, "E_GATE_CLOCK 校准时钟格式无效")
    now, u = reading
    require(
        type(now) is type(u) is int
        and 0 <= u <= 1001
        and target - ISSUE <= now - u
        and now + u < target,
        "E_GATE_CLOCK 时钟或不确定度越过签发窗口",
    )
    return now, u


def _load(raw, pin, *, policy=False):
    require(
        type(raw) is bytes
        and 0 < len(raw) <= (4096 if policy else LIMIT)
        and type(pin) is str
        and sha(raw) == pin,
        "E_GATE_BINDING 证据字节与独立锚不一致",
    )
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_float=Decimal)
    except (ValueError, DecimalException, RecursionError):
        raise Rejected("E_GATE_EVIDENCE 证据格式损坏或含重复键") from None
    if policy:
        fields(obj, "schema", "maxAgeMs", "maxDriftBps", "maxRiskBps")
        require(
            obj["schema"] == "autosali.drift-policy.v1"
            and all(
                type(obj[k]) is int and 0 <= obj[k] <= 10000 for k in ("maxDriftBps", "maxRiskBps")
            )
            and type(obj["maxAgeMs"]) is int
            and 0 < obj["maxAgeMs"] <= ISSUE
            and encode(obj) == raw,
            "E_GATE_EVIDENCE 风险策略格式或限值错误",
        )
    return obj


def _number(x):
    # 原始十进制精确计算，避免二进制浮点把阈值上方的观测舍入到阈值内。
    if type(x) is int:
        require(abs(x) < 10**12)
    else:
        require(
            type(x) is Decimal
            and x.is_finite()
            and -48 <= x.as_tuple().exponent <= 12
            and x.copy_abs() < 10**12
        )
    return x


def _group(roster, row, t, cutoff, proofs):
    fields(roster, "targetMs", "members", "excluded")
    fields(row, "targetMs", "forecast", "labels", "receivedMs")
    members, excluded = roster["members"], roster["excluded"]
    forecast, labels = row["forecast"], row["labels"]
    require(
        type(roster["targetMs"]) is type(row["targetMs"]) is int
        and roster["targetMs"] == row["targetMs"] == t
        and type(row["receivedMs"]) is int
        and t + 120 * MINUTE <= row["receivedMs"] <= cutoff,
        "E_GATE_CLOCK 格次不连续、实收过早或晚于观测",
    )
    require(
        type(members) is list
        and 0 < len(members) <= 1024
        and all(type(k) is str and k and k.strip() == k for k in members)
        and len(set(members)) == len(members)
        and type(forecast) is type(labels) is type(excluded) is dict
        and forecast.keys() == labels.keys() == set(members) > excluded.keys(),
        "E_GATE_BINDING 名单、预测、标签键或可评集合不完整",
    )
    if excluded:
        require(
            proofs
            and proofs[0]["targetMs"] == t
            and proofs[0]["excluded"] == excluded
            and row["receivedMs"] <= proofs[0]["receivedMs"] <= cutoff,
            "E_GATE_EVIDENCE 缺少与本格相符的独立缺标证据",
        )
        proofs.pop(0)
    error = low = high = Fraction(0)
    tail = 0
    for name in members:
        f, y = forecast[name], labels[name]
        fields(f, "p", "q05", "q95")
        p = Fraction(_number(f["p"]))
        left, right = _number(f["q05"]), _number(f["q95"])
        require(0 <= p <= 1 and left <= right, "E_GATE_EVIDENCE 概率或收益区间异常")
        fields(y, *PERIODS)
        missing = []
        for k in PERIODS:
            if y[k] is None:
                missing.append(k)
            else:
                _number(y[k])
        if missing:
            require(
                excluded.get(name) == {"reason": "missing-label", "periods": missing},
                "E_GATE_EVIDENCE 排除键、原因或缺标期限错误",
            )
            low += p - 1
            high += p
        else:
            require(name not in excluded, "E_GATE_EVIDENCE 禁止排除完整标签")
            error += p - (y["15"] > 0)
            tail += int(not left <= y["15"] <= right)
    n, m = len(members), len(excluded)
    return (
        n,
        m,
        error / (n - m),
        Fraction(tail, n - m),
        (error + low) / n,
        (error + high) / n,
        Fraction(tail + m, n),
    )


def _assess(key, receipts, anchors, cutoff):
    roster = _load(_source(receipts.roster, key), anchors.roster_sha256)
    rows = _load(_source(receipts.rows, key), anchors.receipt_sha256)
    require(
        type(roster) is type(rows) is list and len(roster) == len(rows) == COUNT,
        "E_GATE_EVIDENCE 未取得全部连续 96 格",
    )
    proofs = []
    if anchors.exclusion_sha256 is not None:
        proofs = _load(_source(receipts.exclusions, key), anchors.exclusion_sha256)
        require(type(proofs) is list and 0 < len(proofs) <= COUNT)
        for item in proofs:
            fields(item, "targetMs", "receivedMs", "excluded")
            require(type(item["targetMs"]) is type(item["receivedMs"]) is int)
    history = anchors.history_slots
    require(
        type(history) is tuple
        and tuple(sorted(set(history))) == history
        and all(
            type(t) is int and key[0] - 104 * STEP <= t <= key[0] - 9 * STEP and t % STEP == 0
            for t in history
        ),
        "E_GATE_BINDING 历史补充窗口异常",
    )
    totals = [0] * 7
    for i, (group, row) in enumerate(zip(roster, rows, strict=True)):
        t = key[0] - (1560 - 15 * i) * MINUTE
        if t in history:
            audit = row.pop("history")
            fields(audit, "schema", "inputSha256", "cutoffMs", "computedUpperMs")
            require(
                audit["schema"] == "autosali.public-replay.v1"
                and re.fullmatch("[0-9a-f]{64}", audit["inputSha256"])
                and type(audit["cutoffMs"]) is type(audit["computedUpperMs"]) is int
                and audit["cutoffMs"] == t - MINUTE
                and row["receivedMs"] <= audit["computedUpperMs"] <= cutoff,
                "E_GATE_BINDING 历史基准时钟或输入不符",
            )
        values = _group(group, row, t, cutoff, proofs)
        totals = [a + b for a, b in zip(totals, values, strict=True)]
    require(not proofs, "E_GATE_EVIDENCE 多余、错序或重复的缺标证据")
    n, m, err, tail, low, high, risk = totals

    # 每格等权。缺一期也保留该键的原始分母与最坏情况，同时约束可评子集。
    def bps(v):
        return ceil(abs(v) * 10000 / COUNT)

    return n, m, max(map(bps, (err, low, high))), max(map(bps, (tail, risk))), bps(err), bps(tail)


def check(*, target_ms, input_sha256, policy_raw, clock, receipts):
    """检查一个不可复用的目标格。失败抛 Rejected，调用方须保留既有保护。"""
    require(
        type(target_ms) is int
        and 10**12 <= target_ms < 10**13
        and target_ms % STEP == 0
        and type(input_sha256) is str
        and re.fullmatch("[0-9a-f]{64}", input_sha256)
        and type(receipts) is Receipts,
        "E_GATE_BINDING 本格或受信收件源无效",
    )
    key = target_ms, input_sha256
    began = monotonic_ns()
    start, margin = _clock(clock, target_ms)
    a = _anchor(receipts, key)
    cutoff = a.observed_ms - a.uncertainty_ms
    try:
        policy = _load(policy_raw, a.policy_sha256, policy=True)
        require(
            target_ms - policy["maxAgeMs"] <= cutoff
            and a.observed_ms + a.uncertainty_ms < target_ms,
            "E_GATE_STALE 观测不在策略准入窗内",
        )
        values = _assess(key, receipts, a, cutoff)
    except (ValueError, TypeError, KeyError, ArithmeticError, RecursionError) as exc:
        if type(exc) is Rejected and str(exc).startswith("E_GATE_"):
            raise
        raise Rejected("E_GATE_EVIDENCE 缺少必填字段或含非法数值") from None
    require(_anchor(receipts, key) == a, "E_GATE_BINDING 核验期间锚点变化")
    now, u = _clock(clock, target_ms)
    elapsed = monotonic_ns() - began
    require(
        elapsed >= 0 and now >= start and a.observed_ms + a.uncertainty_ms <= now - u,
        "E_GATE_CLOCK 时钟倒退或观测来自未来",
    )
    latest = max(now + u, start + margin + (elapsed + 999999) // 1000000)
    require(
        latest < target_ms and latest - cutoff <= policy["maxAgeMs"],
        "E_GATE_STALE 核验完成时已超时",
    )
    result = Result(a, a.observed_ms, a.uncertainty_ms, now, u, *values)
    require(result.drift_bps <= policy["maxDriftBps"], "E_GATE_DRIFT 完整或可评漂移超限")
    require(result.risk_bps <= policy["maxRiskBps"], "E_GATE_RISK 完整或可评风险超限")
    return result
