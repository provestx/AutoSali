"""重放 44 币月末热缓存。账户、签发耗时和预测为合成值，禁止交易。
运行真实调度、公开页验证及登记逻辑。时钟按比例加速，跳过两格已热后的空等区段。
通过 PYTHONPATH 在解压的前版或本版中单独运行，不能作为交易验收。"""

import asyncio
import json
import time
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal as D
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import httpx
from test_account import swap
from test_demo_fifteen import Frozen

from autosali import demo_fifteen as ff
from autosali import demo_target_market as tm
from autosali.control import demo as controller
from autosali.demo_candle_cache import Pages
from autosali.demo_scan import quotes
from autosali.okx import features
from autosali.updates.streaming import Prefix

T = int(datetime(2026, 12, 30, 7, 30, tzinfo=UTC).timestamp() * 1000)
START = T - 1017000
NAMES = [tm.BTC, tm.ETH] + [f"C{i}-USDT-SWAP" for i in range(2, 44)]
PRODUCTS = [
    swap(s.split("-")[0], instFamily=s[:-5], uly=s[:-5], listTime="1600000000000") for s in NAMES
]


def price(n, t):
    return 100 + 20 * n + (t // 60000) % 3


def warm():
    pfx = {}
    cutoff = START // 60000 * 60000
    for n, k in enumerate(NAMES):
        p = Prefix(k, T - 900000)
        while p.next_open < cutoff:
            p.extend(
                k,
                [
                    {
                        "open_ms": t,
                        "confirmed": True,
                        "received_ms": cutoff + 100,
                        "ready_ms": cutoff + 200,
                        "open": price(n, t),
                        "high": price(n, t) + 2,
                        "low": price(n, t) - 2,
                        "close": price(n, t) + 1,
                        "volume": 1.0,
                    }
                    for t in range(p.next_open, min(p.next_open + 300 * 60000, cutoff), 60000)
                ],
            )
        pfx[k] = p
    return pfx


class Clock:
    def __init__(self, speed):
        self.begin = time.monotonic()
        self.speed = speed
        self.delta = 0.0

    def monotonic(self):
        return (time.monotonic() - self.begin) * self.speed + self.delta

    def sleep(self, seconds):
        time.sleep(seconds / self.speed)

    def now(self):
        return START + int(self.monotonic() * 1000)

    def time_ns(self):
        return self.now() * 1000000

    def monotonic_ns(self):
        return int(self.monotonic() * 1e9)

    def jump(self, at):
        self.delta += (at - self.now()) / 1000

    def real(self):
        current = self.monotonic()
        self.begin = time.monotonic()
        self.delta = current
        self.speed = 1


def run(service=1, mode="ok", batch=0.22, speed=15, real=False):
    path = Path(ff.__file__).parents[2].name
    seed = warm()
    clock = Clock(speed)

    calls = []
    records = []
    trace = []

    class Model(Frozen):
        def batch(self, items, catalog):
            started = clock.now()
            clock.sleep(batch)
            trace.append(("batch", started - T, clock.now() - T, len(items)))
            output = super().batch(items, catalog)
            for row in output.values():
                row.update(return_bps=0.0, inference_started_ms=started, issued_at_ms=clock.now())
            return output

    model = Model()
    model.capability = replace(model.capability, first=T - 900000, until=T + 3600000)
    model.info["frozen"] = T - 9000000
    loop = ff.Run(model, model.policy, 5, START)

    def get(req):
        assert req.method == "GET" and req.url.path == "/api/v5/market/history-candles"
        q = req.url.params
        k = q["instId"]
        i = NAMES.index(k)
        count = int(q["limit"])
        end = int(q["after"])
        calls.append([clock.now() - T, k, count, end - T])
        clock.sleep(0.045)
        rows = []
        for j in range(count):
            t = end - (j + 1) * 60000
            assert t + 60000 <= clock.now()
            px = price(i, t)
            rows.append(
                [str(t), str(px), str(px + 2), str(px - 2), str(px + 1), "1", "0.01", "1", "1"]
            )
        if mode == "lag12" and end == T - 60000 and clock.now() - end < 12000:
            rows[0][8] = "0"
        if mode == "brokenref" and end == T - 60000 and count in (31, 37):
            rows[0][8] = "0"
        return httpx.Response(200, json={"data": rows, "code": "0"})

    feed = features.Features(httpx.MockTransport(get), clock=clock)
    feed.specs = dict.fromkeys(NAMES)

    class Public:
        features = feed

        def account_clock(self):
            return clock.now()

        def three_market(self):
            feed.demo_catalog = feed.public_catalog = {
                "received_ms": clock.now(),
                "data": PRODUCTS,
                "code": "0",
            }
            prices = {
                k: (D(1000 - i), D(1), clock.now() - 50)
                for i, k in enumerate(NAMES[: 37 if clock.now() >= T else 44])
            }
            trace.append(("catalog", clock.now() - T, len(prices)))
            return {}, set(NAMES), 0, prices

        def fifteen_quotes(self):
            count = (
                44
                if clock.now() < T - 900000
                else (0 if mode == "empty" else 37 if mode == "shrink" else 44)
            )
            trace.append(("quote", clock.now() - T, count))
            if mode == "quote_fail" and clock.now() >= T - 900000:
                raise ValueError
            tickers = [
                {
                    "instId": k,
                    "instType": "SWAP",
                    "ts": str(
                        clock.now() - (5100 if mode == "stale" and clock.now() > T - 900000 else 50)
                    ),
                    "bidPx": "100",
                    "askPx": "100.01",
                    "bidSz": "1",
                    "askSz": "1",
                    "volCcy24h": "10000",
                }
                for k in NAMES[:count]
            ]
            px = quotes(
                SimpleNamespace(get=lambda *a, **kw: tickers, server_ms=clock.now),
                {k: SimpleNamespace(tick=D(".01"), lot=D(1)) for k in NAMES},
            )
            trace.append(("accepted", clock.now() - T, len(px)))
            return px

    api = Public()
    api.three_market()
    m = loop.market
    m.previous = tm.catalog(feed, T - 900000)[0]
    m.series = seed
    m.pages = {
        k: Pages(
            None,
            k,
            v.month,
            m.previous[k],
            *([("1600000000000",) * 2] if hasattr(m, "listed") else []),
        )
        for k, v in seed.items()
    }

    class Session:
        def __init__(self):
            self._binding = SimpleNamespace(api=api)
            self._view = {}
            self._state = {}
            self._review = True  # 不准入场，没有任何订单接口
            self._active = Event()
            self._closing = Event()

        def timeline_ms(self):
            return clock.now()

        def _save(self, *events, **changes):
            records.extend(events)
            self._state.update(changes)

    s = Session()
    s._active.set()
    acct = SimpleNamespace(positions={})
    jumped = set()
    api._unknown = False
    s._view.update(
        verified=True,
        hasPosition=False,
        pending=False,
        state="running",
        source="fixture",
        threeMinute=True,
        sessionId="fixture",
    )
    s.close = lambda: None
    ctrl = SimpleNamespace(
        session=s,
        closed=False,
        connected=True,
        pending=("tick", None),
        wake=SimpleNamespace(clear=lambda: None, wait=lambda: None),
        resident=SimpleNamespace(close=lambda: None),
        view=s._view.copy(),
    )

    async def sleeper(action, delay):
        assert delay is not None
        if T - 17000 < clock.now() < T:
            trace.append(("pause", clock.now() - T, round(delay * 1000)))
        clock.sleep(delay)
        raise TimeoutError

    def work(op, keys):
        assert op == "tick"
        if hasattr(loop, "before_account"):
            loop.before_account(s)
        if clock.now() > T - 70000:
            if T - 18000 < clock.now() < T:
                trace.append(("work", clock.now() - T))
            clock.sleep(service)
        elif clock.now() - START > 200:
            clock.sleep(1)
        now = clock.now()
        before = loop.next
        loop.flat_account = acct
        s._view["lastAccountAt"] = clock.now()
        loop.step(s, acct)
        v = s._view
        event = (
            now - T,
            len(m.candidates),
            len(m.warm),
            len(m.ready),
            len(m.failed),
            v.get("fifteenPredicted"),
            v.get("fifteenOutcome", {}).get("target", 0) - T,
        )
        if (now >= T - 68000 and now < T + 15000) or (now <= T - 850000 and now > T - 960000):
            trace.append(event)
        if now >= before and before == T:
            trace.append(("rolled", event, v.get("experimentStatus")))
        target = loop.next
        if (
            target not in jumped
            and m.target == target
            and len(m.warm) >= len(m.candidates)
            and target - now > 75000
            and now < T
        ):
            jumped.add(target)
            trace.append(("warm", event))
            clock.jump(target - 71000)
            if target == T and real:
                clock.real()
        if clock.now() > T + 75000:
            ctrl.closed = True
        return s._view.copy()

    ctrl._work = work
    from unittest.mock import patch

    scheduling = SimpleNamespace(wait_for=sleeper, to_thread=asyncio.to_thread)
    with (
        patch.object(controller, "asyncio", scheduling),
        patch.object(tm, "time", clock),
        patch.object(features, "time", clock),
    ):
        asyncio.run(controller.DemoController._run(ctrl))
    loop.close()
    if m.thread:
        m.thread.join(3)
    window = [
        e
        for e in records
        if e.get("targetStart") == T and e.get("predictionKind") == "fifteen_minute"
    ]
    finals = [c for c in calls if c[3] == -60000]
    info = {
        "version": path,
        "mode": mode,
        "service": service,
        "batch": batch,
        "real": real,
        "predicted": len(window),
        "totalFinalGets": len(finals),
        "refMs": [c[0] + 60000 for c in finals if c[2] in (31, 37)],
        "finalOutcome": s._view.get("fifteenOutcome"),
        "getBounds": [finals[0][0], finals[-1][0]] if finals else [],
        "trace": trace,
    }
    print(json.dumps(info, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=("ok", "lag12", "brokenref", "empty", "stale", "shrink", "quote_fail"),
        default="lag12",
    )
    parser.add_argument("--speed", type=int, default=10)
    parser.add_argument("--service", type=float, default=1)
    parser.add_argument("--batch", type=float, default=0.2)
    parser.add_argument("--real-tail", action="store_true", help="最后 71 秒及其后使用原速")
    args = parser.parse_args()
    assert 1 <= args.speed <= 20 and 0 <= args.service <= 30 and 0 <= args.batch <= 10
    run(args.service, args.mode, args.batch, args.speed, args.real_tail)
