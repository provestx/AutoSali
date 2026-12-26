"""白名单请求与严格解码。凭证只在发送已签名的私有 GET 时接触请求。"""

import base64
import hmac
import os
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

import httpx

ORIGIN = "https://openapi.okx.com"
SYMBOL = re.compile(r"[A-Z0-9]{1,40}-USDT-SWAP")
NUMERIC = re.compile(r"-?[0-9]{1,32}(?:\.[0-9]{1,32})?")
UID = re.compile(r"[1-9][0-9]{0,31}")


class Rejected(ValueError):
    """只包含本地生成的诊断文字，不带原始响应、标识或请求头。"""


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
    PRODUCTS = "account/instruments"
    LEVERAGE = "account/leverage-info"
    POSITIONS = "account/positions"
    ORDERS = "trade/orders-pending"
    ALGOS = "trade/orders-algo-pending"
    FILLS = "trade/fills"

    @property
    def private(self) -> bool:
        return self.value.startswith(("account/", "trade/"))


def check_environment() -> None:
    if os.environ.get("AUTOOKX_ENV", "demo") != "demo":
        raise Rejected("仅允许 demo 环境")
    if any(k in os.environ for k in ("AUTOOKX_BASE_URL", "AUTOOKX_WS_URL", "AUTOOKX_LIVE_KEY")):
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


@dataclass(frozen=True, slots=True, repr=False)
class DemoKeys:
    uid: str
    key: str
    secret: str
    passphrase: str

    def __post_init__(self):
        if not UID.fullmatch(self.uid) or not all(
            s.isascii() and s.isprintable() and s.strip() == s and s
            for s in (self.key, self.secret, self.passphrase)
        ):
            raise Rejected("模拟专户 UID 或凭证缺失、格式不符")

    @classmethod
    def from_env(cls):
        check_environment()
        if os.environ.get("AUTOOKX_ENV") != "demo":
            raise Rejected("账户预检须显式指定 AUTOOKX_ENV=demo")
        return cls(
            *(
                os.environ.get("AUTOOKX_DEMO_" + part, "")
                for part in ("UID", "KEY", "SECRET", "PASSPHRASE")
            )
        )

    def signature(self, stamp: str, target: bytes) -> str:
        raw = stamp.encode("ascii") + b"GET" + target
        return base64.b64encode(hmac.digest(self.secret.encode(), raw, "sha256")).decode("ascii")


def iso_utc(ms: int) -> str:
    return (
        datetime.fromtimestamp(ms // 1000, UTC).strftime("%Y-%m-%dT%H:%M:%S") + f".{ms % 1000:03d}Z"
    )


class Reader:
    """一个同步读会话。只有校时后才能访问私有接口，私有请求从不自动重试。"""

    def __init__(
        self, client: httpx.Client, keys: DemoKeys | None = None, *, read_only_key: bool = False
    ):
        check_environment()
        self.client = client
        self.keys = keys
        self.read_only_key = read_only_key
        self._offset: int | None = None
        self._synced_at = 0.0

    def sync(self) -> int:
        self._offset = None
        start = now_ms()
        server = timestamp(single(self.get(Endpoint.TIME)).get("ts"))
        end = now_ms()
        if end < start or max(abs(start - server), abs(end - server)) >= 30_000:
            raise Rejected("本机时钟或网络延迟超过签名窗口")
        self._offset = server - (start + end) // 2
        self._synced_at = time.monotonic()
        return server

    def server_ms(self) -> int:
        if self._offset is None or time.monotonic() - self._synced_at > 60:
            raise Rejected("请先校验服务器时钟")
        return now_ms() + self._offset

    def get(self, endpoint: Endpoint, **query: str) -> list:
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
        response = self.client.send(request, auth=None, follow_redirects=False)
        response.raise_for_status()
        obj = response.json()
        if not isinstance(obj, dict) or obj.get("code") != "0":
            code = obj.get("code") if isinstance(obj, dict) else None
            if code == "50101":
                raise Rejected("密钥与模拟环境不匹配，禁止切换站点")
            if code == "50102":
                raise Rejected("交易所拒绝签名时间，请重新校时")
            if code == "50011":
                raise Rejected("交易所限频，请稍后重试")
            raise Rejected("交易所未返回成功状态")
        if not isinstance(obj.get("data"), list):
            raise Rejected("接口缺少数据列表")
        return obj["data"]
