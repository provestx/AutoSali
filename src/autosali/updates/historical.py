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
from .targets import DYNAMIC, READERS, ROUTED, route

OHLCV = ("open", "high", "low", "close", "volume")
GOLDEN = {"all", "disagree", "fallback", "missing_c", "missing_d", "no_risk", "only_d", "warmup"}


def _primary(group, count, t, freeze, symbol=BTC):
    fields(group, "symbol", "bars")
    bars = group["bars"]
    require(group["symbol"] == symbol and type(bars) is list and len(bars) == count <= 44640, BAD)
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
        quiet = (
            symbol != BTC
            and index < count - 61
            and finite(row["volume"])
            and row["volume"] == 0
            and row["open"] == row["high"] == row["low"] == row["close"]
        )
        require(
            all(
                finite(row[k]) and 1e-18 <= row[k] < 1e18 for k in (OHLCV[:-1] if quiet else OHLCV)
            ),
            BAD,
        )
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
        self.last = self.month = self.symbol = None
        self.bars = []

    def predict(self, request, *, preview=False, prefix_state=None):
        from .research_replay import _series

        names = ("target_start_ms", "as_of_ms", "horizon_seconds")
        symbol, spec = route(self.meta, request)
        transfer = symbol != BTC
        extra = ("extrapolate", "instrument", "btc_reference") if transfer else ()
        fields(request, *extra, *names, "primary", "secondary", "missing", "continuation", "dual")
        t, now, horizon = (request[k] for k in names)
        require(
            all(type(v) is int for v in (t, now, horizon))
            and 0 < t < 253402300800000
            and (
                (self.meta.get("runtime") in READERS and t % MINUTE == 0 and t - MINUTE <= now < t)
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
        require(
            type(more) is bool
            and (not more or (self.month == month and self.symbol == symbol and self.last < t)),
            BAD,
        )
        require(
            type(absent) is list
            and len(absent) <= 3
            and all(k in ("B", "C", "D") for k in absent)
            and len(set(absent)) == len(absent),
            BAD,
        )
        count = (t - self.last) // MINUTE if more else max(61, prefix)
        freeze = now if preview else t - 10000
        technical = None
        if prefix_state is not None:
            # 仅接收宿主按签名契约从本币连续月初前缀预热的匿名特征。外部文件入口无此参数。
            state = prefix_state
            require(
                not more
                and not preview
                and self.meta.get("runtime") in READERS
                and state["symbol"] == symbol
                and state["month"] == origin
                and state["end"] == t - MINUTE
                and state["ready"] <= freeze
                and len(state["technical"]) == (20 if prefix >= 54 else 0),
                BAD,
            )
            count, technical = 61, state["technical"]
        incoming = _primary(request["primary"], count, t, freeze, symbol)
        history = (self.bars + incoming)[-max(61, prefix) :] if more else incoming
        ref = _series(request["btc_reference"], BTC, t, freeze, count=37)[0] if transfer else None
        if transfer:
            n = min(len(incoming), len(ref))
            require(
                any(a[3] != b for a, b in zip(incoming[-n:], ref[-n:], strict=True)),
                "外推目标须有独立行情",
            )
        if symbol == ETH:
            require(request["secondary"] is None, "ETH 外推仅使用 BTC 对齐参照")
            eth = ref[-31:]
        else:
            eth = _series(request["secondary"], ETH, t, freeze, count=31)[0]
        dual = _dual(request["dual"], t, freeze)
        btc = history[-61:]
        c, v = ([r[i] for r in btc] for i in (3, 4))
        x = _inputs(c, v, eth)
        w = self.model
        p, fallback, base_q = _estimate(w["A"][month]["C4"], x)
        use_b = prefix >= 54 and "B" not in absent
        use_c = "C" not in absent
        vote = direction(w["B"], x, history[-prefix:], technical=technical) if use_b else p
        sequence = btc[-37:]
        if transfer:
            # A/B 使用目标张数，C 才按当分钟等名义折算。严禁使用 BTC 成交量。
            face = float(spec["ctVal"])
            base = float(w["routes"][BTC]["instrument"]["ctVal"]) if "routes" in w else 0.01
            sequence = [
                (*bar[:4], bar[4] * face * bar[3] / (base * price))
                for bar, price in zip(sequence, ref, strict=True)
            ]
            require(all(finite(row[4]) and row[4] > 0 for row in sequence), BAD)
        mean = temporal(w["C"], sequence) if use_c else fallback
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
        self.month, self.last, self.bars, self.symbol = month, t, history, symbol
        result = dict(
            model_id=MODEL,
            version=self.meta["version"],
            symbol=symbol,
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
        if self.meta.get("runtime") in READERS:
            result.update(
                scope="offline-check",
                build=self.meta["build"],
                demo_input=False,
                orders_allowed=False,
                environment="okx-demo",
            )
        if self.meta.get("runtime") in (ROUTED, DYNAMIC):
            result.update(
                native_symbol=BTC,
                extrapolated=transfer,
                experimental=transfer,
                mode="extrapolated" if transfer else "native",
                peer_symbol=BTC if symbol == ETH else ETH,
                risk_status="unvalidated-transfer" if transfer else "native-demo",
                contract_value=spec["ctVal"] if spec else "0.01",
                volume_unit="contracts",
                valid_until_ms=self.meta["valid_until_ms"],
                eligible_market=True,
            )
        return result


def verify(docs):
    source, target = docs["inputs.json"], docs["targets.json"]
    require(source["synthetic"] is target["synthetic"] is True, BAD)
    inputs, targets = source["vectors"], target["vectors"]
    meta = docs["manifest.json"]
    require(inputs.keys() == targets.keys() and 1 <= len(inputs) <= 64, BAD)
    if meta.get("runtime") in (ROUTED, DYNAMIC):
        names = {v["primary"]["symbol"] for v in inputs.values()}
        require(BTC in names and ETH in names and len(names) >= 3, BAD)
        if meta["runtime"] == ROUTED:
            require(names == set(meta["routes"]), BAD)
    else:
        require(inputs.keys() == GOLDEN, BAD)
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
