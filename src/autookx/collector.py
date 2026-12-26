"""只读采集任务。分批提交，重启后只补缺失区间，失败留下范围及错误种类。"""

import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from decimal import Decimal

import httpx
import psycopg

from .market import BARS, DAY, HOUR, PriceKind, funding, pages, window
from .okx.products import Catalog, catalog
from .okx.wire import Endpoint, Reader, Rejected, now_ms
from .store import MarketStore, database


class Pacer:
    """进程内共享公开数据下载节流器，按单个接口的限频留余量。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.next_at = {}

    def wait(self, endpoint: Endpoint):
        seconds = {
            Endpoint.ARCHIVE: 0.5,
            Endpoint.ANNOUNCEMENTS: 0.45,
            Endpoint.FUNDING: 0.25,
            Endpoint.PUBLIC: 0.2,
            Endpoint.TIME: 0.23,
        }.get(endpoint, 0.14)
        with self.lock:
            wait = self.next_at.get(endpoint, 0.0) - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self.next_at[endpoint] = time.monotonic() + seconds


class DownloadReader(Reader):
    def __init__(self, client: httpx.Client, pacer: Pacer):
        super().__init__(client)
        self.pacer = pacer

    def get(self, endpoint: Endpoint, **query: str) -> list:
        if endpoint.private:
            raise Rejected("公开采集器禁止访问账户")
        for attempt in range(3):
            self.pacer.wait(endpoint)
            wait = 2**attempt
            try:
                return super().get(endpoint, **query)
            except httpx.HTTPStatusError as exc:
                if attempt == 2 or exc.response.status_code not in {429, 502, 503, 504}:
                    raise
                after = exc.response.headers.get("Retry-After", "0")
                if not after.isdecimal() or int(after) > 60:
                    raise
                wait = max(wait, int(after))
            except (httpx.TransportError, Rejected) as exc:
                if attempt == 2 or (isinstance(exc, Rejected) and "限频" not in str(exc)):
                    raise
            time.sleep(wait)
        raise AssertionError


@dataclass(frozen=True, slots=True)
class Coverage:
    symbol: str
    kind: str
    interval: int
    start: int
    end: int
    inserted: int
    missing: int
    outcome: str


def backfill(
    reader: Reader,
    store: MarketStore,
    symbol: str,
    bar: str,
    start: int,
    end: int,
    kind: PriceKind = "trade",
) -> Coverage:
    interval = BARS[bar]
    window(symbol, interval, start, end)
    if end > now_ms():
        raise Rejected("回补区间仍未结束")
    inserted = 0
    outcome = "完整"
    try:
        for a, b in store.missing(symbol, kind, interval, start, end):
            for batch in pages(reader, symbol, bar, a, b, kind):
                inserted += store.write(batch, kind, now_ms())
    except (httpx.HTTPError, ValueError, ArithmeticError) as exc:
        outcome = str(exc) if isinstance(exc, Rejected) else type(exc).__name__
    missing = store.missing(symbol, kind, interval, start, end)
    if missing and outcome == "完整":
        outcome = "数据缺失"
    store.audit(symbol, kind, interval, start, end, missing, outcome, inserted)
    return Coverage(
        symbol,
        kind,
        interval,
        start,
        end,
        inserted,
        sum((b - a) // interval for a, b in missing),
        outcome,
    )


def capture_catalog(reader: Reader, store: MarketStore) -> tuple[int, Catalog]:
    stamp = reader.sync()
    rows = reader.get(Endpoint.PUBLIC, instType="SWAP")
    products = catalog(rows, stamp)
    observed = reader.server_ms()
    store.snapshot(observed, "公开合约", {"清单": rows, "排除": products.excluded})
    return observed, products


def archive(
    dsn: str,
    symbols: list[str],
    days: int,
    specs: list[tuple[str, PriceKind]],
    *,
    workers: int = 3,
    include_funding: bool = True,
    progress: Callable[[dict], None] | None = None,
    end: int | None = None,
) -> list[dict]:
    if days <= 0 or not 1 <= workers <= 4:
        raise Rejected("历史天数或并发数无效")
    pacer = Pacer()
    with httpx.Client(timeout=15) as http, database(dsn) as conn:
        api = DownloadReader(http, pacer)
        observed, public = capture_catalog(api, MarketStore(conn))
        end = end if end is not None else observed // HOUR * HOUR
        if end % HOUR or end > observed:
            raise Rejected("历史终点须为已结束的 UTC 整点")
        start = end - days * DAY
        requested = sorted(set(symbols or public.products))
        if not requested:
            raise Rejected("采集清单为空")

        def group(names: list[str]):
            results = []
            with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as db:
                db.execute("SET search_path TO autookx, pg_temp")
                store = MarketStore(db)
                for name in names:
                    details = []
                    for bar, kind in specs:
                        details.append(asdict(backfill(api, store, name, bar, start, end, kind)))
                    rates: dict[int, Decimal] = {}
                    status = "未请求"
                    if include_funding:
                        try:
                            rates = funding(api, name, start, end)
                            store.write_funding(name, rates)
                            status = "已读取" if rates else "数据缺失"
                        except (ValueError, httpx.HTTPError, ArithmeticError) as exc:
                            status = type(exc).__name__
                        store.audit(name, "funding", 0, start, end, [], status, len(rates))
                    row = {
                        "合约": name,
                        "当前公开初筛": name in public.products,
                        "区间": [start, end],
                        "行情": details,
                        "资金费条数": len(rates),
                        "资金费状态": status,
                    }
                    if progress:
                        progress(row)
                    results.append(row)
            return results

        with ThreadPoolExecutor(max_workers=workers) as pool:
            chunks = pool.map(group, [requested[i::workers] for i in range(workers)])
            return sorted((row for part in chunks for row in part), key=lambda r: r["合约"])
