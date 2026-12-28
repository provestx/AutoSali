"""以同一进程可见时钟取样。价格保留原始十进制，方向与策略选择分离。"""

from collections import defaultdict, deque
from decimal import Decimal as D
from decimal import localcontext
from threading import Lock
from uuid import uuid4

from ..okx.wire import number, timestamp
from . import MINUTE, NS, PRODUCTS, SWAPS, clocks, missing


def uid():
    return uuid4().hex


def times(recv, ready):
    return {
        f"{part}{clock}Ns": str(v) if v is not None else None
        for part, pair in (("recv", recv), ("ready", ready))
        for clock, v in zip(("Utc", "Mono"), pair, strict=True)
    }


def bar(raw, recv, ready, conn, channel):
    if not isinstance(raw, list) or len(raw) != 9 or raw[8] != "1":
        raise ValueError
    start = timestamp(raw[0])
    o, h, l, c = [number(x, positive=True) for x in raw[1:5]]
    for x in raw[5:8]:
        number(x)
    if start % MINUTE or not l <= min(o, c) <= max(o, c) <= h:
        raise ValueError
    if ready is None:
        ready = clocks()
    return dict(
        barId=uid(),
        openMs=start,
        endExclusiveMs=start + MINUTE,
        open=raw[1],
        high=raw[2],
        low=raw[3],
        close=raw[4],
        volume=raw[5],
        volumeUnit="contracts",
        confirm=True,
        source="OKX",
        exchangeTsMs=start,
        exchangeTimeSpec="bar_open",
        connectionId=conn,
        channel=channel,
        sourceSeq=None,
        prevSeq=None,
        continuity="snapshot",
        **times(recv, ready),
        missingReasons={"sourceSeq": "not_published", "prevSeq": "not_published"},
    )


def mid(q):
    return (D(q["bidPx"]) + D(q["askPx"])) / 2


def usable(q, g):
    if not q or not q.get("bidPx"):
        return "no_snapshot"
    ex = q["exchangeTsMs"] * NS
    if not ex <= int(q["recvUtcNs"]) <= int(q["readyUtcNs"]) <= g * NS or int(
        q["recvMonoNs"]
    ) > int(q["readyMonoNs"]):
        return "clock"
    if g * NS - ex > 2000 * NS:
        return "stale"
    if not 0 < D(q["bidPx"]) < D(q["askPx"]):
        return "crossed"
    return None


class Books:
    def __init__(self):
        self.lock = Lock()
        self.history = defaultdict(lambda: deque(maxlen=2400))
        self.breaks = defaultdict(lambda: deque(maxlen=2048))
        self.segment = uid()
        self.duplicates = 0
        self.late = 0
        self.latencies = deque(maxlen=5000)

    def reset(self, symbols, at=None):
        with self.lock:
            stamp = at if at is not None else clocks()[0]
            for sym in symbols:
                self.breaks[sym].append(stamp)
                self.history[sym].clear()
            self.segment = uid()

    def add(self, sym, item, conn, recv, ready=None):
        if sym not in PRODUCTS:
            raise ValueError
        b, a = item["bids"][0], item["asks"][0]
        for x in (b[0], b[1], a[0], a[1]):
            number(x, positive=True)
        seq = item.get("seqId")
        prev = item.get("prevSeqId")
        if any(x is not None and type(x) is not int for x in (seq, prev)):
            raise ValueError
        q = {
            "bidPx": b[0],
            "askPx": a[0],
            "bidSz": b[1],
            "askSz": a[1],
            "exchangeTsMs": timestamp(item["ts"]),
            "connectionId": conn,
            "sourceSeq": seq,
            "prevSeq": prev,
        }
        with self.lock:
            hist = self.history[sym]
            prior = hist[-1] if hist else None
            broken = False
            if prior:
                last = prior["sourceSeq"]
                if seq is not None and last is not None:
                    broken = seq < last or (prev is not None and prev != -1 and prev != last)
                    if seq == last:
                        self.duplicates += 1
                if prior["exchangeTsMs"] > q["exchangeTsMs"]:
                    broken = True
                    self.late += 1
                if prior["connectionId"] != conn:
                    broken = True
            if ready is None:
                ready = clocks()
            if broken:
                hist.clear()
                self.breaks[sym].append(ready[0])
                self.segment = uid()
            # books5 是全量快照，不能用相邻 seqId 必须差一的增量规则。
            q.update(
                **times(recv, ready),
                clockSegment=self.segment,
                continuity="resync" if broken else "snapshot",
            )
            hist.append(q)
            self.latencies.append(ready[1] - recv[1])
            return broken

    def at(self, sym, g, *, endpoint=False):
        with self.lock:
            q = next(
                (x for x in reversed(self.history[sym]) if int(x["readyUtcNs"]) <= g * NS), None
            )
        reason = usable(q, g)
        out = dict.fromkeys(
            (
                "bidPx",
                "askPx",
                "bidSz",
                "askSz",
                "exchangeTsMs",
                "sourceSeq",
                "prevSeq",
                "connectionId",
                "clockSegment",
                "recvUtcNs",
                "recvMonoNs",
                "readyUtcNs",
                "readyMonoNs",
            )
        )
        out.update(q or {"continuity": "gap"})
        return missing(
            dict(
                **out,
                channel="books5",
                gridMs=None if endpoint else g,
                endpointMs=g if endpoint else None,
                quoteId=uid(),
                sizeUnit="contracts" if sym in SWAPS else "base",
                snapshotValid=not reason,
                invalidReason=reason,
                missingReasons={"gridMs" if endpoint else "endpointMs": "not_applicable"},
            ),
            reason or "not_published",
        )

    def interrupted(self, sym, t):
        with self.lock:
            return any(
                (t - 180000) * NS <= stamp <= t * NS
                for s in (sym, sym[:-5])
                for stamp in self.breaks[s]
            )


def pair(swap, spot):
    if not all(x["snapshotValid"] for x in (swap, spot)):
        return None
    if (
        swap["clockSegment"] != spot["clockSegment"]
        or abs(int(swap["recvUtcNs"]) - int(spot["recvUtcNs"])) > 1000 * NS
    ):
        return None
    with localcontext() as ctx:
        ctx.prec = 50
        return (mid(swap) / mid(spot) - 1) * 10000


def basis(points, broken):
    if len(points) != 181:
        raise ValueError
    past = [v for v in points[:-1] if v is not None]
    current = points[-1]
    mean = sum(past) / len(past) if past else None
    sigma = (sum((v - mean) ** 2 for v in past) / len(past)).sqrt() if past else None
    why = (
        "continuity"
        if broken
        else "current"
        if current is None
        else "history"
        if len(past) < 144
        else "sigma"
        if sigma < D("0.01")
        else None
    )
    z = None if why else min(4, max(-4, (current - mean) / sigma))

    def f(n):
        return float(n) if n is not None else None

    return {
        "validHistoryN": len(past),
        "currentValid": current is not None,
        "basisBps": f(current),
        "basisMeanBps": f(mean),
        "basisStdBps": f(sigma),
        "basisZ": f(z),
        "fallback": bool(why),
        "fallbackReason": why,
    }


def outcome(start, end):
    a, b = map(D, (start, end))
    if not a.is_finite() or not b.is_finite() or min(a, b) <= 0:
        raise ValueError
    return {"returnBps": float((b / a - 1) * 10000), "labelUp": b > a, "isFlat": b == a}
