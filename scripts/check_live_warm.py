"""离线对照实时采集。指定 PYTHONPATH=待测版本/src:tests，仅替换时钟和 HTTP。"""

import argparse
import time
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

import httpx
from test_warm_routes import SPEC, T

from autosali.flow_checkpoint import Cache
from autosali.flow_history_feed import _Asset
from autosali.flow_market_feed import (
    FEES,
    FREEZE,
    HISTORY,
    HOUR,
    LENGTH,
    MINUTE,
    RECENT,
    STEP,
    Book,
    Public,
)


def response(route, params):
    after = int(params["after"])
    if route == FEES:
        return [
            {
                "instId": params["instId"],
                "instType": "SWAP",
                "fundingTime": str(k),
                "fundingRate": "0.0001",
                "realizedRate": "0.0001",
                "formulaType": "withRate",
                "method": "current_period",
            }
            for k in range(
                (after - 1) // (8 * HOUR) * 8 * HOUR,
                int(params.get("before", after - 35 * HOUR)),
                -8 * HOUR,
            )
        ]
    assert route in (HISTORY, RECENT)
    return [
        [str(after - i * MINUTE), "1", "2", "1", "2", "2", "2", "3", "1"]
        for i in range(1, int(params["limit"]) + 1)
    ]


def seed(root, catalog):
    """上一轮历史采集保留的分钟，结束于 T−2×STEP，不造预测、标签或授权。"""
    cache = Cache(root)
    feed = Public(Event())
    after = T - 2 * STEP

    def get(route, **kw):
        return response(route, kw), T - STEP - 1000, 0

    feed.get = get
    try:
        for spec in catalog.values():
            asset = _Asset(spec)
            for offset in range(0, 4411, 300):
                bars = feed.bars(spec, after - offset * MINUTE, min(300, 4411 - offset))
                asset.bars.update((b.open_ms, b) for b in bars)
            assert cache.checkpoint(asset)
    finally:
        feed.close()


def run(root, catalog, stage, t, book, *, stress=False):
    started = time.monotonic()
    at = t - STEP + 1000
    calls = Counter()
    if book is None:
        book = Book(Public(Event()))
        book.store = Cache(root)
    feed = book.feed
    failed = set()
    if stress:
        # 设定 270 秒预热预算，时钟跟随实耗推进。单次故障，不重演任何真实会话。
        at = t - 350_000
        feed.clock = feed.sync = lambda: (at + int(1000 * (time.monotonic() - started)), 0)
    else:
        feed.clock = feed.sync = lambda: (at, 0)

    def get(url, params, headers):
        route = url.split("/api/v5/")[1]
        calls[route] += 1
        time.sleep(0.035)
        rows = response(route, params)
        key = (route, params["instId"])
        if stress and key not in failed:
            number = int(key[1].split("-")[0][1:])
            if (route == RECENT and number < 16) or (route == HISTORY and 16 <= number < 20):
                failed.add(key)
                raise httpx.ReadTimeout("offline")
            if route == HISTORY and 20 <= number < 24:
                failed.add(key)
                rows.pop()
        return httpx.Response(200, json={"code": "0", "data": rows})

    feed.client.get = get
    book.prepare(t, catalog)
    book.warm_end = ((at - 5000) // MINUTE) * MINUTE
    if hasattr(book, "collect"):
        fees, errors, gaps = book.collect(None, None)
    else:
        _, gaps = feed.batch(book.warm, book.names, book.end - 20000)
        fees, errors = feed.batch(book.funding, book.names, book.end - 10000, attempts=2)
    print(
        stage,
        "分钟与结算",
        round(time.monotonic() - started, 3),
        len(catalog) - len(gaps),
        len(fees),
        calls,
        "复用分钟",
        sum(getattr(book, "hits", {}).values()),
        flush=True,
    )
    if stress:
        print("故障数", len(failed), "两项均齐", len(set(fees) - set(gaps)), flush=True)
        return book
    assert not gaps and not errors and len(fees) == len(catalog)
    assert all(len(b) == LENGTH - 15 for b in book.cache.values())
    at = book.end + 2000
    tails, gaps = feed.batch(book.tail, book.names, t - FREEZE - 1000)
    assert not gaps and len(tails) == len(catalog)
    if hasattr(book, "flush"):
        book.flush()
    print(stage, "含补尾", round(time.monotonic() - started, 3), len(tails), calls, flush=True)
    return book


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=279)
    parser.add_argument("--legacy", action="store_true", help="测试旧版迁移和两种缓存共存时的重启")
    parser.add_argument("--stress", action="store_true", help="测试限时下的网络与缺页重读")
    args = parser.parse_args()
    catalog = {
        f"X{i}-USDT-SWAP": SPEC | {"instId": f"X{i}-USDT-SWAP", "ctValCcy": f"X{i}"}
        for i in range(args.count)
    }
    with TemporaryDirectory() as directory:
        root = Path(directory)
        if args.stress:
            run(root, catalog, "限时", T, None, stress=True).feed.close()
            return
        if args.legacy:
            seed(root, catalog)
            run(root, catalog, "升级", T, None).feed.close()
            run(root, catalog, "双缓存重启", T + STEP, None).feed.close()
            return
        old = run(root, catalog, "冷启动", T, None)
        old.feed.close()
        del old
        book = run(root, catalog, "重启", T + STEP, None)
        run(root, catalog, "滚动", T + 2 * STEP, book)
        book.feed.close()


if __name__ == "__main__":
    main()
