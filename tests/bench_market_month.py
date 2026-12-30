"""纯内存 GET。真实线程池、节流器、分钟校验、指标、缓存。无账户、权重及交易接口。"""

import json
import math
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from test_account import swap

from autosali import demo_target_market
from autosali.demo_target_market import BTC, ETH, MINUTE, PAGE, Market
from autosali.okx import features
from autosali.updates.streaming import month_start

MONTH = 1796083200000  # UTC 2026-12-01
SNAPSHOT = SimpleNamespace(policy=SimpleNamespace(accepts=lambda *a: True), capability=None)


def simulate(size, minute, seconds, home, *, accelerate=False, damage=None):
    names = [BTC, ETH] + [f"C{i}-USDT-SWAP" for i in range(2, size)]
    products = [
        swap(s.split("-")[0], instFamily=s[:-5], uly=s[:-5], listTime="1600000000000")
        for s in names
    ]
    target = MONTH + minute * MINUTE
    assert target % 900000 == 0 and month_start(target) == MONTH
    calls = []
    start = time.monotonic()

    # 加速组冻结“现在”在最后 50 秒采集窗，只量离线吞吐与请求数。
    def now():
        return (
            target - seconds * 1000 + (0 if accelerate else int((time.monotonic() - start) * 1000))
        )

    def get(req):
        assert req.method == "GET" and req.url.path == "/api/v5/market/history-candles"
        q = req.url.params
        s, end, n = q["instId"], int(q["after"]), int(q["limit"])
        assert s in names and 0 < n <= PAGE
        calls.append((s, end, n))
        b = 100 + 20 * names.index(s)
        rows = [
            [
                str(end - (i + 1) * MINUTE),
                str(b),
                str(b + 3),
                str(b - 2),
                str(b + (end // MINUTE - i) % 3),
                "1",
                "0.01",
                "1",
                "1",
            ]
            for i in range(n)
        ]
        if s == damage:
            rows[0][-1] = "0"
        return httpx.Response(200, json={"code": "0", "data": rows})

    f = features.Features(httpx.MockTransport(get), clock=SimpleNamespace(now=now))
    f.specs = dict.fromkeys(names)
    f.demo_catalog = f.public_catalog = {"code": "0", "data": products, "received_ms": now()}
    m = Market(home)
    prices = {s: (1000 - i, 1, now()) for i, s in enumerate(names)}
    # last 为低成交额原仓，观察调度优先级
    # 离线组冻结调度器的等待预算，完整跑完全部页，不推断有多少币能赶上。
    timer = SimpleNamespace(monotonic=lambda: 0) if accelerate else time
    with (
        patch.object(features, "INTERVAL", 0 if accelerate else features.INTERVAL),
        patch.object(demo_target_market, "time", timer),
    ):
        m.begin(f, prices, size, target, [names[-1]], SNAPSHOT)
        m.thread.join(timeout=1000)
        assert not m.thread.is_alive()
    assert len(m.candidates) == size
    out = {
        "n": size,
        "minute": minute,
        "initial_seconds": seconds,
        "accelerated": accelerate,
        "damaged": damage,
        "calls": len(calls),
        "reused": len(m.reused),
        "ready": len(m.ready),
        "failed": len(m.failed),
        "held_ready": names[-1] in m.ready,
        "elapsed_s": round(time.monotonic() - start, 3),
    }
    print(json.dumps(out), flush=True)
    values = {k: v["prefix"]["technical"] for k, v in m.ready.items()}
    if accelerate:
        assert len(values) == size and not m.failed
        return values
    assert names[-1] in m.ready
    target += 900000
    time.sleep(21)
    seconds = 889
    start = time.monotonic()
    calls.clear()
    f.demo_catalog = f.public_catalog = {"code": "0", "data": products, "received_ms": now()}
    prices = {s: (1000 - i, 1, now()) for i, s in enumerate(names)}
    m.begin(f, prices, size, target, [names[-1]], SNAPSHOT)
    m.thread.join(940)
    assert not m.thread.is_alive()
    print(
        "grid 2",
        len(calls),
        len(m.ready),
        len(m.failed),
        len(m.reused),
        names[-1] in m.ready,
        time.monotonic() - start,
        flush=True,
    )
    assert len(m.ready) == size and not m.failed


if __name__ == "__main__":
    for n in (39, 100, 256, 400):
        pages = math.ceil((29 * 1440 + 390 - 1) / PAGE)
        print(
            n,
            "symbols",
            pages,
            "pages each, ideal minimum interval seconds",
            round((pages * n + 2 - 1) * features.INTERVAL, 2),
            flush=True,
        )
    if "--month-end" in sys.argv:
        with tempfile.TemporaryDirectory() as tmp:
            simulate(39, 42150, 50, Path(tmp))
        sys.exit(0)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)
        # UTC 12 月 30 日 06:30，冷机、重启、损坏一个已落盘中间页
        minute = 29 * 1440 + 390
        cold = simulate(39, minute, 50, path, accelerate=True)
        warm = simulate(39, minute, 50, path, accelerate=True)
        (path / "public-1m-v1" / BTC / "12").write_bytes(b"damaged")
        repaired = simulate(39, minute, 50, path, accelerate=True)
        assert cold == warm == repaired and len(cold) == 39
