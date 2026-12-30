"""可选的匿名分钟线。仅有两个固定公开 GET，不共享认证、连接、回执或写入通道。"""

import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import BoundedSemaphore, Lock
from uuid import uuid4

import httpx

from . import wire
from .demo import DemoError, bar_error
from .products import catalog

BATCH = 4
INTERVAL = 0.14
MISMATCH = "公开合约与模拟合约的面值或规格未核实。"


class Features:
    anonymous = True

    def __init__(self, transport=None, *, clock=None):
        if transport is not None and not isinstance(transport, httpx.MockTransport):
            raise wire.Rejected("只接受离线夹具")
        self.account_clock = clock.now if clock else wire.now_ms
        self.transport = transport
        self.specs = {}
        self.excluded = {}
        self.cache = {}
        self.lock = Lock()
        self.slots = BoundedSemaphore(BATCH)
        self.after = 0
        self.until = 0

    def public_client(self):
        return httpx.Client(
            transport=self.transport,
            timeout=1.4,
            trust_env=False,
            follow_redirects=False,
            limits=httpx.Limits(max_connections=BATCH, max_keepalive_connections=BATCH),
        )

    def _get(self, route, params, *, client=None):
        if route not in (wire.Endpoint.PUBLIC, wire.Endpoint.CANDLES):
            raise wire.Rejected("非匿名行情白名单")
        # 标签和预热各有独立工作线程，但总在途量和发起间隔共享同一个上限。
        with self.slots:
            return self._read_public(route, params, client)

    def _read_public(self, route, params, client):
        with self.lock:
            if self.until > time.monotonic():
                raise DemoError("rate_limit", "公开行情暂缓读取")
            time.sleep(max(0, self.after - time.monotonic()))
            self.after = time.monotonic() + INTERVAL
        status = None
        try:
            request = httpx.Request("GET", f"{wire.ORIGIN}/api/v5/{route.value}", params=params)
            with self.public_client() if client is None else nullcontext(client) as conn:
                reply = conn.send(request)
            recv = time.time_ns(), time.monotonic_ns()
            status = reply.status_code
            if status == 429:
                with self.lock:
                    self.until = time.monotonic() + 30
                raise DemoError("rate_limit", "公开行情限频")
            if status != 200 or reply.headers.get("x-simulated-trading", "0") != "0":
                raise DemoError("protocol", "公开行情来源不可用")
            body = reply.json()
            if isinstance(body, dict) and body.get("code") in ("50011", "50040"):
                with self.lock:
                    self.until = time.monotonic() + 30
                raise DemoError("rate_limit", "公开行情限频")
            if (
                not isinstance(body, dict)
                or body.get("code") != "0"
                or not isinstance(body.get("data"), list)
            ):
                raise DemoError("protocol", "公开行情结构异常")
            if route == wire.Endpoint.CANDLES:
                return wire.ReceivedCandles(body["data"], recv)
            return body["data"]
        except DemoError as exc:
            error = exc
        except (ValueError, RecursionError):
            error = DemoError("protocol", "公开行情响应无法解析")
        except (httpx.HTTPError, OSError) as exc:
            error = DemoError(
                "timeout" if isinstance(exc, httpx.TimeoutException) else "network",
                "公开行情未取得",
            )
        error.demo_trace = (route.name, uuid4().hex, status)
        raise error

    def match(self, products, at, *, isolate=False):
        self.cache.clear()
        self.specs.clear()
        self.excluded.clear()
        raw = self._get(wire.Endpoint.PUBLIC, {"instType": "SWAP"})
        self.public_catalog = {"received_ms": self.account_clock(), "code": "0", "data": raw}
        try:
            if isolate:
                from ..demo_scan import unambiguous

                raw = unambiguous(raw)
            public = catalog(raw, at).products
        except wire.Rejected:
            error = DemoError("protocol", "公开合约清单结构或内容无效")
            error.demo_trace = ("PUBLIC", uuid4().hex, 200)
            error.diagnostic = "public_catalog"
            raise error from None
        # 同名、同基币、同面值、同结算的线性永续。报价精度及下单步长各用本市场规则。
        for symbol, demo in products.items():
            live = public.get(symbol)
            if not live:
                self.excluded[symbol] = "public_missing"
            elif live.contract_value != demo.contract_value:
                self.excluded[symbol] = "public_face"
            elif live.listed_ms > at // 60000 * 60000 - 31 * 60000:
                self.excluded[symbol] = "public_history"
            else:
                self.specs[symbol] = (live, demo, at)

    def metadata(self, symbol):
        live, demo, _ = self.specs[symbol]
        return {
            "faceValue": format(live.contract_value, "f"),
            "featureTick": format(live.tick, "f"),
            "demoTick": format(demo.tick, "f"),
            "featureLot": format(live.lot, "f"),
            "demoLot": format(demo.lot, "f"),
        }

    def _load(self, symbol, anchor):
        if symbol not in self.specs:
            raise DemoError("validation", MISMATCH)
        if not 0 <= self.account_clock() - self.specs[symbol][2] < 240000:
            raise bar_error("public_expired")
        params = {
            "instId": wire.check_symbol(symbol),
            "bar": "1m",
            "after": str(anchor),
            "limit": "31",
        }
        for attempt in range(2):
            if not anchor <= self.account_clock() < anchor + 60000:
                raise bar_error("bar_rollover")
            rows = self._get(wire.Endpoint.CANDLES, params)
            received = self.account_clock()
            if not anchor <= received < anchor + 60000:
                raise bar_error("bar_rollover")
            ready = len(rows) == 31 and all(
                isinstance(r, list)
                and len(r) == 9
                and r[8] == "1"
                and r[0] == str(anchor - (i + 1) * 60000)
                for i, r in enumerate(rows)
            )
            if ready or attempt or received >= anchor + 58000:
                return rows, received
            time.sleep(0.18)

    def prepare(self, symbols, anchor):
        self.cache.clear()

        def fetch(symbol):
            try:
                return self._load(symbol, anchor)
            except DemoError as exc:
                return exc

        with ThreadPoolExecutor(max_workers=BATCH) as pool:
            for symbol, value in zip(symbols, pool.map(fetch, symbols), strict=True):
                self.cache[(symbol, anchor)] = value

    def research_minutes(self, symbol, anchor):
        item = self.cache.pop((symbol, anchor), None)
        if isinstance(item, DemoError):
            raise item
        return item if item is not None else self._load(symbol, anchor)
