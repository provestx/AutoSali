"""本地历史试算。只消费有界的数值数据，不加载发布物中的程序或连接账户。"""

import math
from datetime import UTC, datetime

from .payload import decode, fields, require, trusted

MINUTE = 60_000
DAY = 86_400_000
BTC = "BTC-USDT-SWAP"
ETH = "ETH-USDT-SWAP"
HEADS = ("H-A-C4-W24", "H-B-LGB-cost-W24", "H-C-TCN-SSL-W24", "H-D-ATT")
MODEL = "H2-E-BCD-W24"
QUANTILES = ("q05_bps", "q50_bps", "q95_bps")
FLAGS = {
    "scope": "offline-development",
    "execution_enabled": False,
    "signal_qualified": False,
    "release_approved": False,
}
PERIOD = "仅限登记的历史格，不得用于当前行情或模拟执行"
BAD = "历史试算数据、时钟或维度不符"


def request_row(stream):
    """输入只允许一个不含重复字段的 JSON 对象。"""
    raw = stream.read(65_537)
    require(len(raw) <= 65_536, BAD)
    return decode(raw)


def finite(x):
    return type(x) in (int, float) and abs(x) < 1e30 and math.isfinite(x)


def _clock(row, *, combination):
    start, now, seconds = (row[k] for k in ("target_start_ms", "as_of_ms", "horizon_seconds"))
    require(all(type(v) is int for v in (start, now, seconds)), BAD)
    require(
        start % 900_000 == 0
        and start % DAY <= DAY - 30 * MINUTE
        and start - MINUTE <= now <= start - 5000,
        PERIOD,
    )
    require(0 < start < 253402300800000, PERIOD)
    month = datetime.fromtimestamp(start // 1000, UTC).strftime("%Y-%m")
    require(("2026-05" if combination else "2026-03") <= month <= "2026-07", PERIOD)
    require(seconds == 900 if combination else seconds in (180, 300, 900, 1800), BAD)
    return start, now, seconds, month


def _result(model, start, now, seconds, probability, mean, quantiles, **extra):
    low, median, high = quantiles
    require(
        all(finite(v) for v in (probability, mean, low, median, high))
        and 0 < probability < 1
        and low <= median <= high,
        BAD,
    )
    return {
        "model_id": model,
        "symbol": BTC,
        "target_start_ms": start,
        "target_end_ms": start + 1000 * seconds,
        "as_of_ms": now,
        "input_cutoff_utc_ms": start - MINUTE,
        "horizon_seconds": seconds,
        "probability_up": probability,
        "raw_up": probability >= 0.5,
        "return_bps": mean,
        **dict(zip(QUANTILES, quantiles, strict=True)),
        **extra,
        **FLAGS,
    }


def compose(row):
    """只接收同一历史格的冻结专家输出。独立判向不替换概率。"""
    fields(
        row, "symbol", "target_start_ms", "as_of_ms", "horizon_seconds", "window_months", "heads"
    )
    start, now, seconds, _ = _clock(row, combination=True)
    require(
        row["symbol"] == BTC and type(row["window_months"]) is int and row["window_months"] == 24,
        BAD,
    )
    heads = row["heads"]
    fields(heads, *HEADS)
    times = ("target_start_ms", "cutoff_ms", "ready_ms")
    for head in heads.values():
        if head is None:
            continue
        fields(head, "ok", *times, "p_up", "return_bps", *QUANTILES)
        require(
            type(head["ok"]) is bool
            and all(type(head[k]) is int for k in times)
            and head["target_start_ms"] == start
            and head["cutoff_ms"] == start - MINUTE
            and start - MINUTE <= head["ready_ms"] <= now,
            BAD,
        )
        require(
            all(finite(head[k]) for k in ("p_up", "return_bps", *QUANTILES))
            and 0 < head["p_up"] < 1
            and head["q05_bps"] <= head["q50_bps"] <= head["q95_bps"],
            BAD,
        )
    valid = {key: value for key, value in heads.items() if value and value["ok"]}
    a, b, c, d = HEADS
    require(a in valid, "缺少可用的概率及回退头")
    require(
        b not in valid
        or datetime.fromtimestamp(start // 1000, UTC).day != 1
        or start % DAY >= 60 * MINUTE,
        "月初首小时尚未完成判向预热",
    )
    direction = b if b in valid else a
    center = c if c in valid else a
    spread = [key for key in (b, d) if key in valid] or [a]
    up = valid[direction]["p_up"] >= 0.5
    mean = valid[center]["return_bps"]
    q = [
        mean + math.fsum(valid[k][name] - valid[k]["return_bps"] for k in spread) / len(spread)
        for name in QUANTILES
    ]
    return _result(
        MODEL,
        start,
        now,
        seconds,
        valid[a]["p_up"],
        mean,
        q,
        decision_up=up,
        decision_source=direction,
        mean_source=center,
        quantile_sources=spread,
        direction_mean_agree=mean > 0 if up else mean < 0,
    )


def _series(group, symbol, start, now, *, count=None):
    fields(group, "symbol", "bars")
    rows = group["bars"]
    require(
        group["symbol"] == symbol
        and type(rows) is list
        and (
            len(rows) == count
            if count is not None
            else (len(rows) == 31 or (symbol == BTC and len(rows) == 61))
        ),
        BAD,
    )
    close, volume = [], []
    for i, bar in enumerate(rows):
        fields(bar, "open_ms", "confirmed", "close", "volume", "received_ms", "ready_ms")
        t, recv, ready = (bar[name] for name in ("open_ms", "received_ms", "ready_ms"))
        require(
            all(type(v) is int for v in (t, recv, ready))
            and t == start - (len(rows) + 1 - i) * MINUTE
            and t + MINUTE <= recv <= ready <= now
            and bar["confirmed"] is True,
            BAD,
        )
        require(all(finite(bar[k]) and 1e-18 <= bar[k] < 1e18 for k in ("close", "volume")), BAD)
        close.append(float(bar["close"]))
        volume.append(float(bar["volume"]))
    return close, volume


def _rms(prices, n):
    return math.sqrt(math.fsum((prices[j] / prices[j - 1] - 1) ** 2 for j in range(-n, 0)) / n)


def _scale(change, vol, n):
    return math.tanh(change / (max(0.0001, vol) * math.sqrt(n)))


def _inputs(prices, volumes, reference):
    steps = (1, 3, 10, 30)
    moves = [prices[-1] / prices[-1 - n] - 1 for n in steps]
    vol = _rms(prices, 30)
    lo, hi = min(prices[-30:]), max(prices[-30:])
    pos = (prices[-1] - lo) / (hi - lo) if hi > lo else 0.5
    x = [_scale(r, vol, n) for r, n in zip(moves, steps, strict=True)]
    x.extend(int(r > 0) - int(r < 0) for r in moves)
    x.extend(
        [
            pos,
            math.log(max(0.0001, vol) * 10000),
            math.log(max(0.0001, _rms(prices, 10)) / max(0.0001, vol)),
            math.log(max(0.01, 10 * math.fsum(volumes[-3:]) / math.fsum(volumes[-30:]))),
        ]
    )
    if len(prices) == 61 and reference is not None:
        for n in (60, 30):
            x.append(_scale(prices[-1] / (math.fsum(prices[-n:]) / n) - 1, _rms(prices, n), n))
        x.append(_scale(reference[-1] / reference[-31] - 1, _rms(reference, 30), 30))
    return x


def _vector(layer, key, n):
    values = layer[key]
    require(type(values) is list and len(values) == n and all(finite(v) for v in values), BAD)
    return values


def _estimate(layer, x):
    n = len(x)
    averages, scales = (_vector(layer, k, n) for k in ("mean", "std"))
    require(min(scales) > 0, BAD)
    z = [1.0] + [max(-6, min(6, (v - u) / s)) for v, u, s in zip(x, averages, scales, strict=True)]

    def linear(name):
        return math.fsum(a * b for a, b in zip(z, _vector(layer, name, n + 1), strict=True))

    bias, slope = _vector(layer, "calibration", 2)
    logit = bias + slope * linear("logit")
    require(math.isfinite(logit), BAD)
    p = 1 / (1 + math.exp(-min(35, max(-35, logit))))
    mean = linear("return_bps")
    return p, mean, [mean + v for v in _vector(layer, "residual_quantiles_bps", 3)]


def base_forecast(raw, digest, request):
    """历史 24 月滚动折。无折、错币、错时和不完整的输入一律拒绝。"""
    trusted(raw, digest)
    doc = decode(raw)
    require(
        doc["model_id"] == "H-A-C4"
        and doc["primary_seconds"] == 900
        and doc["execution_enabled"] is False
        and doc["release_approved"] is False,
        BAD,
    )
    fields(request, "target_start_ms", "as_of_ms", "horizon_seconds", "primary", "secondary")
    start, now, seconds, month = _clock(request, combination=False)
    bank = doc["windows"]["24"]
    require(month in bank, PERIOD)
    heads = bank[month][str(seconds)]
    primary, secondary = request["primary"], request["secondary"]
    if primary is None:
        require(secondary is None, BAD)
        mode = "constant"
        layer = heads["R"]
        p, mean, q = (
            layer["train_rate"],
            layer["train_return_bps"],
            _vector(layer, "train_quantiles_bps", 3),
        )
    else:
        c, v = _series(primary, BTC, start, now)
        e = _series(secondary, ETH, start, now)[0] if secondary is not None else None
        x = _inputs(c, v, e)
        mode = "C4" if len(x) == 15 else "R"
        p, mean, q = _estimate(heads[mode], x)
    return _result(
        HEADS[0],
        start,
        now,
        seconds,
        p,
        mean,
        q,
        fold_id=month,
        source=mode,
        status="ok" if mode == "C4" else "fallback",
    )
