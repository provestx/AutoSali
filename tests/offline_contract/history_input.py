"""合成分钟证据的时间、波动与组合相关性复算。"""

from decimal import Decimal as D
from math import sqrt

from autosali.strategies.contract import encode, sha
from autosali.updates.payload import require


def history(t, rows):
    import numpy as np

    require(type(t) is int and t % 60000 == 0 and len(rows) == 61)
    prices = []
    for i, (stamp, value) in enumerate(rows):
        require(
            type(stamp) is int
            and stamp == t - (61 - i) * 60000
            and type(value) is str
            and D(value).is_finite()
            and D(value) > 0
        )
        prices.append(float(value))
    require(all(np.isfinite(prices)) and min(prices) > 0)
    changes = np.diff(np.log(prices)) * 10000
    return sha(encode(rows)), D(str(float(changes.std(ddof=1)) * sqrt(15) * 1.645)), changes


def factor(changes, peers, reference):
    import numpy as np

    total = 0.0
    x = changes - changes.mean()
    for series, value in peers:
        y = series - series.mean()
        scale = np.linalg.norm(x) * np.linalg.norm(y)
        corr = np.clip(np.dot(x, y) / scale, 0.0, 1.0) if scale else 1.0
        total += float(corr) * float(value) / float(reference)
    return D(str(sqrt(1 + total)))
