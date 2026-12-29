"""受限历史推理算子。仅 Python 3.12 标准库，文件不能指定函数、算子图或张量尺寸。"""

import itertools
import math

from .payload import require
from .research_replay import BAD, _vector, finite


def _smooth(data, length, factor):
    require(len(data) >= length, BAD)
    values = [math.fsum(data[:length]) / length]
    for value in data[length:]:
        values.append(values[-1] + (value - values[-1]) * factor)
    return values


def _technical(rows, width):
    # 只取从 UTC 月初起已完整闭合的桶。月首不借上月的预热值。
    bars = [rows[i : i + width] for i in range(0, len(rows) - width + 1, width)]
    require(len(bars) >= 18, BAD)
    close = [bar[-1][3] for bar in bars]
    high = [max(row[1] for row in bar) for bar in bars]
    low = [min(row[2] for row in bar) for bar in bars]
    fast, slow = (_smooth(close, n, 2 / (n + 1)) for n in (6, 13))
    line = [a - b for a, b in zip(fast[7:], slow, strict=True)]
    signal = _smooth(line, 5, 1 / 3)
    macd, ema = line[-1], signal[-1]
    hist = macd - ema
    raw = (macd, ema, hist, macd - line[-2], hist - (line[-2] - signal[-2]))
    result = [v / close[-1] * 10_000 for v in raw]
    plus, minus, ranges = [], [], []
    for i in range(1, len(close)):
        rise, fall = high[i] - high[i - 1], low[i - 1] - low[i]
        plus.append(rise if rise > max(0, fall) else 0)
        minus.append(fall if fall > max(0, rise) else 0)
        ranges.append(max(high[i], close[i - 1]) - min(low[i], close[i - 1]))
    p, m, tr = (_smooth(values, 7, 1 / 7) for values in (plus, minus, ranges))
    dx = []
    for a, b, r in zip(p, m, tr, strict=True):
        pos, neg = (100 * (a / r), 100 * (b / r)) if r else (0, 0)
        spread = pos - neg
        dx.append(100 * (abs(spread) / (pos + neg)) if pos + neg else 0)
    adx = _smooth(dx, 7, 1 / 7)[-1]
    trend = (int(spread > 0) - int(spread < 0)) if adx >= 25 else 0
    return result + [pos, neg, adx, spread, trend]


def _trees(trees, x):
    require(type(trees) is list and 0 < len(trees) <= 512, BAD)
    value = 0.0
    for node in trees:
        depth = 0
        while type(node) is list:
            depth += 1
            require(len(node) == 4 and depth <= 32, BAD)
            k, split, left, right = node
            require(type(k) is int and 0 <= k < len(x) and finite(split), BAD)
            node = left if x[k] <= split else right
        require(finite(node), BAD)
        value += node
    return value


def _sigmoid(logit):
    require(finite(logit) and abs(logit) < 700, BAD)
    return 1 / (1 + math.exp(-logit))


def direction(spec, x, rows, *, technical=None):
    if technical is None:
        technical = _technical(rows, 1) + _technical(rows, 3)
    require(len(technical) == 20 and all(finite(v) for v in technical), BAD)
    features = x[:12] + technical
    center, sd = (_vector(spec["scaler"], name, 32) for name in ("mean", "std"))
    require(min(sd) > 0 and spec["scaler"]["clip"] == 5, BAD)
    z = [max(-5, min(5, (v - u) / s)) for v, u, s in zip(features, center, sd, strict=True)]
    rate = spec["base"]
    require(0 < rate < 1 and 0 <= spec["weight"] <= 1 and spec["cap"] == 0.2, BAD)
    delta = spec["weight"] * max(-0.2, min(0.2, _trees(spec["trees"], z)))
    return _sigmoid(math.log(rate) - math.log1p(-rate) + delta) if delta else rate


def _dense(layer, width):
    require(type(layer) is list and len(layer) == 12, BAD)
    for row, bias in layer:
        require(len(row) == width and finite(bias) and all(finite(k) for k in row), BAD)


def _network(net, series):
    projection = net["project"]
    _dense(projection, 9)
    state = [[math.sumprod(row + [1.0], w) + b for w, b in projection] for row in series]
    require(len(net["layers"]) == 5, BAD)
    zeros = [0.0] * 12
    for level, layer in enumerate(net["layers"]):
        _dense(layer, 36)
        dilation = 1 << level
        next_state = []
        for t, row in enumerate(state):
            taps = [state[t - k] if t >= k else zeros for k in (2 * dilation, dilation)]
            vector = taps[0] + taps[1] + row
            values = [math.sumprod(vector, w) + b for w, b in layer]
            require(all(finite(a) and abs(a) < 700 for a in values), BAD)
            next_state.append(
                [v + a / (1 + math.exp(-a)) for v, a in zip(row, values, strict=True)]
            )
        state = next_state
    return state[-1]


def temporal(model, rows):
    require(len(rows) == 37 and type(model["nets"]) is list and len(model["nets"]) == 3, BAD)
    centers, scales = (_vector(model["scales"], k, 8) for k in ("center", "scale"))
    require(min(scales) > 0, BAD)
    signals = []
    for prev, (o, h, low, c, v) in itertools.pairwise(rows):
        movement, body = 10000 * (c / prev[3] - 1), 10000 * (c / o - 1)
        mag, vol = math.log1p(abs(movement)), math.log1p(v)
        channels = (
            math.copysign(mag, movement),
            math.copysign(math.log1p(abs(body)), body),
            (2 * c - low - h) / (h - low) if h > low else 0,
            int(movement > 0) - int(movement < 0),
            math.log1p(10000 * (h - low) / o),
            vol,
            vol - math.log1p(prev[4]),
            mag,
        )
        signals.append(
            [
                min(5, max(-5, (v - u) / s))
                for v, u, s in zip(channels, centers, scales, strict=True)
            ]
        )
    mirror = [[-v for v in s[:4]] + s[4:] for s in signals]
    outputs = []
    for net in model["nets"]:
        left, right = (_network(net, seq) for seq in (signals, mirror))
        change = [(a - b) / 2 for a, b in zip(left, right, strict=True)]
        outputs.append(math.sumprod(change, _vector(net, "readout", 12)))
    return math.fsum(outputs) / 3 * model["std"] * model["multiplier"]
