"""15 分钟历史模型的本机解释器。输入为已核验的五个数据文件，独立于采集和执行。"""

import math
from datetime import UTC, datetime

from .payload import fields, require
from .replay_operators import direction, temporal
from .research_replay import (
    BAD,
    BTC,
    DAY,
    ETH,
    HEADS,
    MINUTE,
    MODEL,
    PERIOD,
    QUANTILES,
    _estimate,
    _inputs,
    _rms,
    _vector,
    finite,
)

OHLCV = ("open", "high", "low", "close", "volume")
GOLDEN = {"all", "disagree", "fallback", "missing_c", "missing_d", "no_risk", "only_d", "warmup"}


def _primary(group, count, t, freeze):
    fields(group, "symbol", "bars")
    bars = group["bars"]
    require(group["symbol"] == BTC and type(bars) is list and len(bars) == count <= 44640, BAD)
    result = []
    for index, row in enumerate(bars):
        fields(row, "open_ms", "confirmed", "received_ms", "ready_ms", *OHLCV)
        start, arrival, ready = (row[k] for k in ("open_ms", "received_ms", "ready_ms"))
        require(
            all(type(k) is int for k in (start, arrival, ready))
            and start == t - (count + 1 - index) * MINUTE
            and row["confirmed"] is True
            and start + MINUTE <= arrival <= ready <= freeze,
            BAD,
        )
        require(all(finite(row[k]) and 1e-18 <= row[k] < 1e18 for k in OHLCV), BAD)
        values = tuple(float(row[k]) for k in OHLCV)
        o, h, low, c, _ = values
        require(low <= min(o, c) and max(o, c) <= h, BAD)
        result.append(values)
    return result


def _dual(mask, t, freeze):
    if mask is None:
        return False
    names = ("first_open_ms", "last_end_ms", "ready_ms")
    fields(mask, *names, "complete")
    checks = mask["complete"]
    require(
        all(type(mask[k]) is int for k in names)
        and mask["first_open_ms"] == t - 62 * MINUTE
        and mask["last_end_ms"] == t - MINUTE <= mask["ready_ms"] <= freeze
        and type(checks) is list
        and len(checks) == 12
        and all(type(x) is bool for x in checks),
        BAD,
    )
    return all(checks)


class Replay:
    """一次历史回放。月内续接必须补齐每分钟，失败不推进状态，月界重新提交前缀。"""

    def __init__(self, docs):
        self.model = docs["model.json"]
        self.meta = docs["manifest.json"]
        self.last = self.month = None
        self.bars = []

    def predict(self, request, *, preview=False):
        from .research_replay import _series

        names = ("target_start_ms", "as_of_ms", "horizon_seconds")
        fields(request, *names, "primary", "secondary", "missing", "continuation", "dual")
        t, now, horizon = (request[k] for k in names)
        require(
            all(type(v) is int for v in (t, now, horizon))
            and 0 < t < 253402300800000
            and (
                (
                    self.meta.get("runtime") == "provmo.bcd.demo.v1"
                    and t % MINUTE == 0
                    and t - MINUTE <= now < t
                )
                if preview
                else (t % 900000 == 0 and t % DAY <= DAY - 30 * MINUTE and now == t - 5000)
            )
            and horizon == 900,
            PERIOD,
        )
        dt = datetime.fromtimestamp(t // 1000, UTC)
        month = dt.strftime("%Y-%m")
        require(month in self.model["A"], PERIOD)
        origin = int(dt.replace(day=1, hour=0, minute=0).timestamp()) * 1000
        prefix = max(0, (t - origin) // MINUTE - 1)
        more, absent = request["continuation"], request["missing"]
        require(type(more) is bool and (not more or (self.month == month and self.last < t)), BAD)
        require(
            type(absent) is list
            and len(absent) <= 3
            and all(k in ("B", "C", "D") for k in absent)
            and len(set(absent)) == len(absent),
            BAD,
        )
        count = (t - self.last) // MINUTE if more else max(61, prefix)
        freeze = now if preview else t - 10000
        incoming = _primary(request["primary"], count, t, freeze)
        history = (self.bars + incoming)[-max(61, prefix) :] if more else incoming
        eth = _series(request["secondary"], ETH, t, freeze)[0]
        dual = _dual(request["dual"], t, freeze)
        btc = history[-61:]
        c, v = ([r[i] for r in btc] for i in (3, 4))
        x = _inputs(c, v, eth)
        w = self.model
        p, fallback, base_q = _estimate(w["A"][month]["C4"], x)
        use_b = prefix >= 54 and "B" not in absent
        use_c = "C" not in absent
        vote = direction(w["B"], x, history[-prefix:]) if use_b else p
        mean = temporal(w["C"], btc[-37:]) if use_c else fallback
        sources = []
        if use_b:
            sources.append(("B", HEADS[1]))
        if dual and "D" not in absent:
            sources.append(("D", HEADS[3]))
        if sources:
            scale = max(1.0, 10000 * _rms(c, 30)) * math.sqrt(15)
            offsets = [_vector(w[k], "residuals", 3) for k, _ in sources]
            q = [mean + scale * math.fsum(col) / len(sources) for col in zip(*offsets, strict=True)]
        else:
            q = [mean + (v - fallback) for v in base_q]
        require(
            0 < p < 1 and 0 < vote < 1 and all(finite(k) for k in (mean, *q)) and q == sorted(q),
            BAD,
        )
        self.month, self.last, self.bars = month, t, history
        result = dict(
            model_id=MODEL,
            version=self.meta["version"],
            symbol=BTC,
            target_start_ms=t,
            target_end_ms=t + 900000,
            horizon_seconds=horizon,
            as_of_ms=now,
            input_cutoff_utc_ms=t - MINUTE,
            observation_freeze_ms=freeze,
            probability_up=p,
            raw_up=p >= 0.5,
            decision_up=vote >= 0.5,
            decision_score=vote,
            decision_source=HEADS[int(use_b)],
            mean_source=HEADS[2] if use_c else HEADS[0],
            quantile_sources=[name for _, name in sources] or [HEADS[0]],
            return_bps=mean,
            direction_mean_agree=mean > 0 if vote >= 0.5 else mean < 0,
            simulated_clock=True,
            execution_enabled=False,
            signal_qualified=False,
            live_enabled=False,
            scope="historical-simulation",
            component_approved=False,
            **dict(zip(QUANTILES, q, strict=True)),
        )
        if self.meta.get("runtime") == "provmo.bcd.demo.v1":
            result.update(
                scope="offline-check",
                build=self.meta["build"],
                demo_input=False,
                orders_allowed=False,
                environment="okx-demo",
            )
        return result


def verify(docs):
    source, target = docs["inputs.json"], docs["targets.json"]
    require(source["synthetic"] is target["synthetic"] is True, BAD)
    inputs, targets = source["vectors"], target["vectors"]
    require(inputs.keys() == targets.keys() == GOLDEN, BAD)
    results = {}
    for key in sorted(inputs):
        actual = Replay(docs).predict(inputs[key])
        expected = targets[key]
        require(
            actual.keys() == expected.keys()
            and all(
                type(v) is type(expected[name])
                and (
                    math.isclose(v, expected[name], abs_tol=1e-9, rel_tol=1e-12)
                    if type(v) is float
                    else v == expected[name]
                )
                for name, v in actual.items()
            ),
            "历史包黄金样例复算不符",
        )
        results[key] = actual
    return results
