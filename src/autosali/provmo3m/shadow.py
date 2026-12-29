"""0.2 仅消费已截止的研究输入。没有网络、委托或策略入口。"""

import math

from .. import demo_three as three
from ..updates.payload import require, trusted
from ..updates.simulation import PACKAGE, WEIGHTS
from . import MINUTE, STEP, dayof


def rms(c, n):
    return math.sqrt(
        math.fsum((a / b - 1) ** 2 for a, b in zip(c[-n:], c[-n - 1 : -1], strict=True)) / n
    )


def scaled(r, s, n):
    return math.tanh(r / (max(s, 0.0001) * math.sqrt(n)))


def features(c, v, e, t):
    lo, hi = min(c[-30:]), max(c[-30:])
    short, long = rms(c, 10), rms(c, 30)
    spans = (1, 3, 10, 30)
    changes = [c[-1] / c[-n - 1] - 1 for n in spans]
    x = [scaled(r, long, n) for n, r in zip(spans, changes, strict=True)]
    x.extend(int(r > 0) - int(r < 0) for r in changes)
    x.extend(
        [
            (c[-1] - lo) / (hi - lo) if hi > lo else 0.5,
            math.log(max(long, 0.0001) * 10000),
            math.log(max(short, 0.0001) / max(long, 0.0001)),
            math.log(max(0.01, 10 * math.fsum(v[-3:]) / math.fsum(v[-30:]))),
        ]
    )
    if len(c) == 61 and e:

        def deviation(n):
            return scaled(c[-1] / (math.fsum(c[-n:]) / n) - 1, rms(c, n), n)

        x.extend(
            [
                deviation(60),
                x[2] * int(t % (15 * MINUTE) == 0),
                deviation(30),
                scaled(e[-1] / e[-31] - 1, rms(e, 30), 30),
            ]
        )
    return x


def evaluate(task, t, c, v, e, base, previous):
    require(type(t) is int and t % STEP == 0 and t - MINUTE >= 1796083200000)
    require(len(c) == len(v) and len(c) in (31, 61) and len(e) in (0, 31))
    require(all(math.isfinite(a) and 1e-18 <= a < 1e18 for a in c + v + e) and 0 <= base <= 1)
    level = task["models"]["C4"]["level"]
    balance = 0
    if previous:
        last, before = previous
        require(last < t and last % STEP == 0 and type(before) is int and abs(before) <= 10)
        if dayof(last)[:7] == dayof(t)[:7]:
            balance = before
    start = balance
    full = len(c) == 61 and bool(e)
    head = "C4" if full else "R"
    m = task["models"][head]
    x = features(c, v, e, t)
    require(all(map(math.isfinite, x)))
    z = [1.0] + [
        max(-6, min(6, (a - b) / s)) for a, b, s in zip(x, m["mean"], m["std"], strict=True)
    ]
    raw = math.fsum(a * b for a, b in zip(z, m["logit"], strict=True))
    intercept, slope = m["calibration"]
    p = 1 / (1 + math.exp(-max(-35.0, min(35.0, intercept + slope * raw))))
    threshold = level + 0.0005 * balance
    up = base >= 0.5
    if full and (vote := p >= threshold) != up:
        nxt = balance + (1 if vote else -1)
        if abs(nxt) <= 10:
            up, balance = vote, nxt
    return {
        "modelVersion": "0.2",
        "modelId": "F15-" + head,
        "weightsSha256": WEIGHTS,
        "packageSha256": PACKAGE,
        "horizonSec": 180,
        "pUp": p,
        "rawUp": p >= 0.5,
        "independentUp": up,
        "referencePUp": base,
        "balanceBefore": start,
        "balanceAfter": balance,
        "executionEnabled": False,
        "signalQualified": False,
    }


def self_check(task):
    # 只登记两个完全合成的已知向量的输出摘要。无私有权重、行情或预测样本。
    t = 1798534800000
    c = [50000 * (1 + (0.001 * ((j * 7) % 17) - 0.008) + 0.0001 * j) for j in range(61)]
    v = [400 + (j * 37) % 101 for j in range(61)]
    e = [2000 * (1 + (0.001 * ((j * 7) % 17) - 0.008) + 0.0001 * j) for j in range(31)]
    p, _ = three.score(task["models"]["A"], t - MINUTE, c[-31:], v[-31:])
    for eth, pin in (
        (e, "a597082a4b861278d4c4acb4b5ce535d9907c474cf96c515016afa1694fffe1e"),
        ([], "d0d907aa0c0c844533156a6d58870d64950611aa6beecd8967b560b54f901080"),
    ):
        result = evaluate(task, t, c, v, eth, p, None)
        trusted(f"{result['pUp']:.12f}/{int(result['independentUp'])}".encode(), pin)
