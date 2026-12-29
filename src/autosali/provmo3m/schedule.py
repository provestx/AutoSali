"""公开研究的 UTC 网格。任何时刻均不向模拟执行通道发送结果。"""

from decimal import Decimal

from . import MINUTE, NS, STEP, SWAPS, digest

LEAD = 10_000
CONTRACT = "provmo.clock.180.v2"
LAGGED = "confirmed_lag1_31.v2"
NATIVE = "native_close_31.v1"
CANDIDATE = "f15_lag1_btc61_eth31.v1"
LENGTHS = dict(zip(SWAPS, (61, 31), strict=True))
INELIGIBLE = {"trainingEligible": False, "independentEligible": False, "independent": False}


def clock_valid(sample, at):
    sampled = sample.get("sampledAtMs")
    return (
        sampled is not None
        and 0 <= at - sampled <= 120_000
        and sampled * NS <= int(sample.get("readyUtcNs", at * NS)) <= at * NS
        and 0 <= sample["uncertaintyMs"]
        and abs(sample["offsetMs"]) + sample["uncertaintyMs"] <= 1000
    )


class Schedule:
    """进程启动时只登记下一个未来窗口。游标只前进，不追造关机期间的预测。"""

    def __init__(self, started):
        from .observation import ObservationSchedule

        self.observation = ObservationSchedule(started)
        self.started = started
        self.target = (started // STEP + 1) * STEP

    def due(self, at):
        return at >= self.target - LEAD

    def issue(self, tape, recorder, at):
        self._legacy(tape, recorder, at)
        self.observation.issue(tape, recorder, at)

    def _legacy(self, tape, recorder, at):
        if not self.due(at):
            return
        t = self.target
        cutoff = t - LEAD
        reason = recorder.clock_failure(cutoff)
        if self.started > cutoff:
            reason = "started_after_cutoff"
        elif at >= t + STEP:
            reason = "scheduler_gap"
        clock = recorder.clock_value
        info = {
            "sampledAtMs": clock.get("sampledAtMs"),
            "readyUtcNs": clock.get("readyUtcNs"),
            "offsetMs": clock.get("offsetMs"),
            "uncertaintyMs": clock.get("uncertaintyMs"),
            "clockSegment": tape.books.segment,
        }
        # 一次事务冻结两个币的样本与输入。提交后另写回执，不能在事务内预填确认时间。
        with tape.batch():
            for sym in SWAPS:
                tape.grid(sym, t, failed=reason, clock_info=info)
        self.target += STEP


def window(tape, sym, end, count, cutoff):
    """只读同进程匿名成交线。晚到的修订不能覆盖截止时可见的版本。"""
    bars = []
    for k in range(end - count * MINUTE, end, MINUTE):
        b = tape.public_bar(sym, tape.source, k, cutoff, current=True)
        if not b:
            return [], "missing_bar" if bars else "warmup"
        if Decimal(b["volume"]) <= 0:
            return [], "zero_volume"
        bars.append(b)
    return bars, None


def candidate(tape, sample_id, t, cutoff, end, failed, bars, pred):
    """仅核验了 0.2 的 BTC 定时观察可附带独立输出；其余保留原始输入证据。"""
    legs = {}
    for sym, count in LENGTHS.items():
        leg_bars, reason = window(tape, sym, end, count, cutoff)
        legs[sym] = {
            "count": len(leg_bars),
            "required": count,
            "barIds": [b["barId"] for b in leg_bars],
            "inputCloses": [b["close"] for b in leg_bars],
            "inputVolumes": [b["volume"] for b in leg_bars],
            "reason": reason,
        }
        if reason and not failed:
            failed = reason
    evidence = {
        "inputVersion": CANDIDATE,
        "scheduledAtMs": t,
        "cutoffMs": cutoff,
        "inputEndExclusiveMs": end,
        "volumeUnit": "contracts",
        "legs": legs,
    }
    checksum = digest(evidence) if not failed else None
    shadow = None
    if tape.shadow is not None and pred and bars and tape.issuing is not None:
        from .shadow import evaluate

        try:
            # 扩展腿缺失只回退至同一截止时刻的 31 根 BTC。绝不借用下一分钟。
            btc, eth = (legs[sym] for sym in SWAPS)
            if not failed and btc["barIds"][-31:] != [b["barId"] for b in bars]:
                raise ValueError
            c = [b["close"] for b in bars] if failed else btc["inputCloses"]
            v = [b["volume"] for b in bars] if failed else btc["inputVolumes"]
            e = [] if failed else eth["inputCloses"]
            result = evaluate(
                tape.shadow,
                t,
                list(map(float, c)),
                list(map(float, v)),
                list(map(float, e)),
                pred[0],
                tape.shadow_state,
            )
            issued = tape.clock()
            if cutoff <= issued < t:
                shadow = dict(**result, generatedAtMs=issued)
                if checksum:
                    shadow["candidateInputSha256"] = checksum
        except (ArithmeticError, ValueError, KeyError, TypeError, IndexError):
            tape.health("simulation_inference_rejected")
    tape.put(
        "candidate_input",
        SWAPS[0],
        key=t,
        sampleId=sample_id,
        modelId="F15",
        status="unavailable" if failed else "ready",
        reason=failed,
        inputSha256=checksum,
        inferencePerformed=bool(shadow and checksum),
        **evidence,
        **INELIGIBLE,
    )
    return shadow


def timing(sample, prediction, receipt):
    """只承认有提交回执的提前预测。延迟与时钟冲突分别计数。"""
    if sample.get("clockContract") != CONTRACT or sample["trigger"] != "grid":
        return "legacy"
    if not prediction:
        return "no_prediction"
    if not receipt:
        return "unsealed"
    t = sample["scheduledAtMs"]
    cutoff = sample["cutoffMs"]
    generated = prediction["generatedAtMs"]
    written = prediction["writtenAtMs"]
    sealed = receipt["sealedAtMs"]
    elapsed = int(receipt["confirmedMonoNs"]) - int(prediction["generatedMonoNs"])
    if (
        elapsed < 0
        or abs((sealed - generated) * NS - elapsed) > 100 * NS
        or t % STEP
        or cutoff != t - LEAD
        or not 0 < int(sample["lastInputReadyUtcNs"]) <= cutoff * NS
        or not cutoff <= generated <= written <= sealed <= receipt["writtenAtMs"]
        or receipt["clockReversed"]
    ):
        return "invalid_clock"
    return "on_time" if sealed < t else "late"
