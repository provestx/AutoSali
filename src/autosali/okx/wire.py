"""模拟盘白名单读请求与签名。Reader 只发 GET，交易请求由独立会话管理。"""

import base64
import hmac
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

import httpx

from autosali.settings import Rejected, group, setting

from .demo_clock import ExchangeTime

ORIGIN = "https://openapi.okx.com"
SYMBOL = re.compile(r"[A-Z0-9]{1,40}-USDT-SWAP")
NUMERIC = re.compile(r"-?[0-9]{1,32}(?:\.[0-9]{1,32})?")
UID = re.compile(r"[1-9][0-9]{0,31}")


class Endpoint(Enum):
    TIME = "public/time"
    PUBLIC = "public/instruments"
    ARCHIVE = "public/market-data-history"
    CANDLES = "market/history-candles"
    RECENT = "market/candles"
    BOOK = "market/books"
    TICKERS = "market/tickers"
    MARK = "public/mark-price"
    MARK_HISTORY = "market/history-mark-price-candles"
    FUNDING = "public/funding-rate-history"
    ANNOUNCEMENTS = "support/announcements"
    CONFIG = "account/config"
    BALANCE = "account/balance"
    BILLS = "account/bills"
    PRODUCTS = "account/instruments"
    LEVERAGE = "account/leverage-info"
    TIERS = "public/position-tiers"
    FEES = "account/trade-fee"
    POSITIONS = "account/positions"
    ORDER = "trade/order"
    ORDERS = "trade/orders-pending"
    HISTORY = "trade/orders-history"
    ALGOS = "trade/orders-algo-pending"
    ALGO = "trade/order-algo"
    FILLS = "trade/fills"

    @property
    def private(self) -> bool:
        return self.value.startswith(("account/", "trade/"))


def check_environment() -> None:
    if setting("AUTOSALI_ENV", "demo") != "demo":
        raise Rejected("仅允许 demo 环境")
    if any(setting(k) is not None for k in ("BASE_URL", "WS_URL", "LIVE_KEY")):
        raise Rejected("不支持自定义交易站点或实盘配置")


def check_symbol(value: Any) -> str:
    if not isinstance(value, str) or not SYMBOL.fullmatch(value):
        raise Rejected("合约标识不在支持范围")
    return value


def number(value: Any, *, positive=False, signed=False) -> Decimal:
    if not isinstance(value, str) or not NUMERIC.fullmatch(value):
        raise Rejected("十进制数值格式异常")
    result = Decimal(value)
    if (not signed and result < 0) or (positive and result <= 0):
        raise Rejected("十进制数值范围异常")
    return result


def timestamp(value: Any) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,15}", value):
        raise Rejected("时间戳异常")
    return int(value)


def objects(rows: Any) -> list[dict]:
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        raise Rejected("接口记录结构异常")
    return rows


def single(rows: Any) -> dict:
    if len(objects(rows)) != 1:
        raise Rejected("接口记录数量异常")
    return rows[0]


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def _signature(secret: str, stamp: str, target: bytes, body: bytes = b"") -> str:
    raw = stamp.encode("ascii") + (b"POST" if body else b"GET") + target + body
    return base64.b64encode(hmac.digest(secret.encode(), raw, "sha256")).decode("ascii")


@dataclass(frozen=True, slots=True, repr=False)
class DemoLookup:
    """只用于首次绑定，未核实 UID 的凭据不能签署余额查询或委托。"""

    key: str
    secret: str
    passphrase: str

    def __post_init__(self):
        if not all(
            isinstance(s, str)
            and s.isascii()
            and s.isprintable()
            and s.strip() == s
            and 0 < len(s) <= 512
            for s in (self.key, self.secret, self.passphrase)
        ):
            raise Rejected("模拟账户凭证缺失、格式不符")

    def signature(self, stamp: str, target: bytes) -> str:
        if target != b"/api/v5/account/config":
            raise Rejected("身份核验只允许查询模拟账户配置")
        return _signature(self.secret, stamp, target)


@dataclass(frozen=True, slots=True, repr=False)
class DemoKeys:
    uid: str
    key: str
    secret: str
    passphrase: str

    def __post_init__(self):
        if not isinstance(self.uid, str) or not UID.fullmatch(self.uid):
            raise Rejected("模拟账户 UID 缺失、格式不符")
        DemoLookup(self.key, self.secret, self.passphrase)

    @classmethod
    def from_env(cls):
        check_environment()
        if setting("AUTOSALI_ENV") != "demo":
            raise Rejected("账户预检须显式指定 AUTOSALI_ENV=demo")
        fields = ("UID", "KEY", "SECRET", "PASSPHRASE")
        values = group("DEMO_", fields)
        return cls(*(values.get(part, "") for part in fields))

    def signature(self, stamp: str, target: bytes, *, body: bytes = b"") -> str:
        if body and target not in (b"/api/v5/trade/order", b"/api/v5/trade/cancel-order"):
            raise Rejected("禁止签署其他模拟写入")
        return _signature(self.secret, stamp, target, body)


def iso_utc(ms: int) -> str:
    return (
        datetime.fromtimestamp(ms // 1000, UTC).strftime("%Y-%m-%dT%H:%M:%S") + f".{ms % 1000:03d}Z"
    )


class ReceivedCandles(list):
    def __init__(self, rows, recv):
        super().__init__(rows)
        self.recv = recv


class Reader:
    """一个同步读会话。只有校时后才能访问私有接口，私有请求从不自动重试。"""

    def __init__(
        self,
        client: httpx.Client,
        keys: DemoKeys | DemoLookup | None = None,
        *,
        read_only_key: bool = False,
    ):
        check_environment()
        self.client = client
        self.keys = keys
        self.read_only_key = read_only_key
        self._offset: int | None = None
        self._synced_at = 0.0
        self.clock = ExchangeTime(lambda: now_ms(), self._clock_error) if keys else None

    @staticmethod
    def _clock_error(check, **values):
        return Rejected("模拟账户时钟未通过验证，请重新校时")

    def sync(self) -> int:
        self._offset = None
        if self.clock is not None:

            def read():
                rows = self.get(Endpoint.TIME)
                try:
                    return timestamp(single(rows).get("ts"))
                except Rejected:
                    raise self.clock.error("clock_invalid") from None

            sample = self.clock.sync(read)
            self._offset = self.clock.anchor.offset
            self._synced_at = time.monotonic()
            return sample
        # 无身份的历史下载和公开巡检不签名，保留单次采样。
        start = now_ms()
        server = timestamp(single(self.get(Endpoint.TIME)).get("ts"))
        end = now_ms()
        if end < start or max(abs(start - server), abs(end - server)) >= 30_000:
            raise Rejected("本机时钟或网络延迟超过签名窗口")
        self._offset = server - (start + end) // 2
        self._synced_at = time.monotonic()
        return server

    def server_ms(self) -> int:
        if self.clock is not None:
            age = int((time.monotonic() - self._synced_at) * 1000)
            if self._offset is None or not 0 <= age < 60000:
                raise self.clock.error("clock_expired", age=age, offset=self._offset)
            return self.clock.now()
        if self._offset is None or time.monotonic() - self._synced_at > 60:
            raise Rejected("请先校验服务器时钟")
        return now_ms() + self._offset

    def _read_request(self, endpoint: Endpoint, **query: str) -> httpx.Request:
        check_environment()
        if not isinstance(endpoint, Endpoint):
            raise Rejected("接口不在只读白名单")
        # 使用独立 Request，避免客户端缺省认证信息、参数、Cookie 或头混入。
        request = httpx.Request(
            "GET",
            f"{ORIGIN}/api/v5/{endpoint.value}",
            params=query,
            headers={"x-simulated-trading": "1", "Accept-Language": "en-US"},
        )
        if endpoint == Endpoint.TIME and self.clock is not None:
            request.headers["Cache-Control"] = "no-cache"
            request.extensions["timeout"] = httpx.Timeout(2.0).as_dict()
        if endpoint == Endpoint.BILLS:
            # 附属读请求与保护核对共用会话线程，缩短每个网络阶段的等待。
            request.extensions["timeout"] = httpx.Timeout(2.0).as_dict()
        if endpoint.private:
            if not self.keys:
                raise Rejected("缺少模拟专户凭证")
            stamp = iso_utc(self.server_ms())
            request.headers.update(
                {
                    "OK-ACCESS-KEY": self.keys.key,
                    "OK-ACCESS-PASSPHRASE": self.keys.passphrase,
                    "OK-ACCESS-TIMESTAMP": stamp,
                    "OK-ACCESS-SIGN": self.keys.signature(stamp, request.url.raw_path),
                    "Content-Type": "application/json",
                }
            )
        return request

    def get(self, endpoint: Endpoint, **query: str) -> list:
        request = self._read_request(endpoint, **query)
        response = self.client.send(request, auth=None, follow_redirects=False)
        if endpoint == Endpoint.CANDLES and query.get("bar") == "1m":
            recv = time.time_ns(), time.monotonic_ns()
            return ReceivedCandles(self._decode(response), recv)
        return self._decode(response)

    def _decode(self, response: httpx.Response) -> list:
        if response.headers.get("x-simulated-trading", "1") != "1":
            raise Rejected("服务器响应与模拟环境不匹配")
        # 欧易在 HTTP 400/401 中也会给出业务码。保留公开行情下载器对 429/5xx 的处理。
        if response.status_code not in (200, 400, 401):
            response.raise_for_status()
        try:
            obj = response.json()
        except (ValueError, RecursionError):
            raise Rejected("交易所返回内容无法核实") from None
        code = obj.get("code") if isinstance(obj, dict) else None
        if code == "50101":
            raise Rejected("密钥与模拟环境不匹配，禁止切换站点")
        if code == "50102":
            raise Rejected("交易所拒绝签名时间，请重新校时")
        if code == "50004":
            raise Rejected("交易所请求超时，结果待核实")
        if code == "50011":
            raise Rejected("交易所限频，请稍后重试")
        if response.status_code != 200 or code != "0":
            raise Rejected("交易所未返回成功状态")
        if not isinstance(obj.get("data"), list):
            raise Rejected("接口缺少数据列表")
        return obj["data"]
