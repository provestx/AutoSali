"""模拟会话私有的 UTC 估计。只有官方 TIME 样本可建立锚点，永不调整系统时钟。"""

import time
from dataclasses import dataclass
from itertools import combinations


def ticks():
    return time.monotonic_ns() // 1_000_000


@dataclass(frozen=True, slots=True)
class Anchor:
    midpoint: int
    server: int
    offset: int
    rtt: int

    def at(self, tick):
        return self.server + (tick - self.midpoint)

    @property
    def uncertainty(self):
        return (self.rtt + 1) // 2 + 1

    def compatible(self, other):
        # 单调轴上的往返区间应重叠。为毫秒取整和节点间抖动留 50ms。
        if other.midpoint - self.midpoint > 5 and other.server <= self.server:
            return False  # 读取时间在推进，拒绝倒退或重复的缓存时间戳。
        diff = abs(self.at(other.midpoint) - other.server)
        return diff <= min(1000, self.uncertainty + other.uncertainty + 50)


class ExchangeTime:
    """只传给行情读取器的纯时钟，不携带连接或身份。失效后仅可投影日志时间。"""

    def __init__(self, wall, error):
        self.wall = wall
        self.error = error
        self.anchor = None
        self.valid = False

    def snapshot(self):
        other = ExchangeTime(self.wall, self.error)
        other.anchor, other.valid = self.anchor, self.valid
        return other

    def timeline(self):
        a = self.anchor
        return a.at(ticks()) if a else self.wall()

    def age_ms(self):
        return ticks() - self.anchor.midpoint if self.anchor else None

    def now(self):
        a = self.anchor
        tick = ticks()
        if not self.valid or not a or not 0 <= tick - a.midpoint < 60000:
            raise self.error("clock_expired", age=tick - a.midpoint if a else None)
        at = a.at(tick)
        offset = at - self.wall()
        if abs(offset - a.offset) > 250:
            raise self.error("clock_jump", offset=offset, age=tick - a.midpoint)
        return at

    def _sample(self, read):
        start, before = ticks(), self.wall()
        ts = read()
        end, after = ticks(), self.wall()
        rtt = end - start
        offset = ts - (before + after) // 2
        if rtt < 0 or abs((after - before) - rtt) > 250:
            raise self.error("clock_jump", rtt=rtt, offset=offset)
        if rtt > 2000:
            raise self.error("clock_rtt", rtt=rtt, offset=offset, age=0)
        if max(abs(ts - before), abs(ts - after)) >= 30000:
            raise self.error("clock_window", rtt=rtt, offset=offset)
        return Anchor((start + end) // 2, ts, offset, rtt)

    def sync(self, read):
        prior = self.anchor
        fresh = self.valid and prior and 0 <= ticks() - prior.midpoint < 50000
        self.valid = False
        first = self._sample(read)
        # 多币逐笔验身份时复核原锚，不让单个响应延长原锚寿命。
        if fresh and prior.compatible(first) and abs(first.offset - prior.offset) <= 250:
            self.valid = True
            return first.server
        samples = (first, self._sample(read), self._sample(read))
        last = samples[-1]
        if any(
            abs(s.offset - last.offset - (s.at(last.midpoint) - last.server)) > 250 for s in samples
        ):
            raise self.error("clock_jump", rtt=last.rtt, offset=last.offset)
        pairs = [(a, b) for a, b in combinations(samples, 2) if a.compatible(b)]
        if not pairs:
            raise self.error("clock_consensus", rtt=last.rtt, offset=last.offset)
        # 最低 RTT 且至少有另一个样本佐证。低延时离群点不能单独获得执行权。
        anchor = min((a for pair in pairs for a in pair), key=lambda s: s.rtt)
        if prior and 0 <= ticks() - prior.midpoint < 60000:
            delta = anchor.server - prior.at(anchor.midpoint)
            if abs(delta) > 1000:
                raise self.error("clock_consensus", rtt=anchor.rtt, offset=anchor.offset)
        self.anchor = anchor
        self.valid = True
        # 余额、回执等时间超前时以已实际观测的有效服务器样本封顶。
        return max(s.server for pair in pairs if anchor in pair for s in pair)
