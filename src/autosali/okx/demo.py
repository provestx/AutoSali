"""OKX 全球站模拟交易。启动、受理、成交与保护核验相互独立。"""

import json
import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from decimal import Decimal
from functools import wraps
from hashlib import sha256
from threading import Lock, RLock
from typing import ClassVar

import httpx

from . import demo_fields as fields
from .account import funds, verify_config
from .contracts import identifier
from .notices import banned_at
from .products import catalog, intersection
from .reconcile import all_pages
from .reconcile import positions as net_positions
from .reviews import quarantined
from .wire import (
    ORIGIN,
    DemoKeys,
    Endpoint,
    Reader,
    Rejected,
    check_environment,
    check_symbol,
    iso_utc,
    number,
    objects,
    single,
    timestamp,
)


class DemoError(Rejected):
    """只允许本地诊断和格式已核实的错误码，禁止拼入第三方异常、响应及账户字段。"""

    def __init__(self, kind: str, message: str, *, code: str = "", unknown: bool = False):
        super().__init__(message)
        self.kind = kind
        self.code = code
        self.unknown = unknown
        self.evidence: Evidence | None = None


@dataclass(repr=False)
class Evidence:
    """不确定时收集的独立快照。None 代表缺少证据，空列表代表该次查询成功且无记录。"""

    order: dict | None = None
    fills: list[dict] | None = None
    positions: list[dict] | None = None
    open_orders: list[dict] | None = None
    stops: list[dict] | None = None


def _failure(code: str, status: int) -> DemoError:
    if code == "50101":
        return DemoError("environment", "凭证与模拟环境不匹配，禁止切换环境", code=code)
    if code in ("50102", "50112", "50036"):
        return DemoError("clock", "请核对系统时间后重新校时", code=code)
    if code in ("50110", "50121"):
        return DemoError("ip", "请核对模拟盘 API 的 IP 白名单与网络", code=code)
    if code in ("50030", "50120", "50123") or status == 403:
        return DemoError("permission", "模拟专户权限不足", code=code)
    if code.startswith("501") or status == 401:
        return DemoError("authentication", "模拟专户签名或身份验证失败", code=code)
    if code in ("50011", "50061") or status == 429:
        return DemoError("rate_limit", "欧易请求限频，请稍后核对", code=code)
    if code == "50004" or status in (408, 504):
        return DemoError("timeout", "模拟盘请求超时", code=code)
    if code == "51603":
        return DemoError("not_found", "暂未查到该委托，不能据此补单", code=code)
    if code == "51016":
        return DemoError("duplicate", "客户端委托号已存在，请核对原单", code=code)
    if status >= 500 or code in ("50001", "50013", "50026"):
        return DemoError("network", "模拟盘服务暂不可用", code=code)
    if code.startswith(("51", "52")):
        return DemoError("rejected", "欧易拒绝了模拟盘请求", code=code)
    return DemoError("protocol", "模拟盘响应无法核实", code=code)


def _rows(response: httpx.Response, client_id: str = "") -> list[dict]:
    """HTTP 失败时也需识别环境错配。单笔写入还需逐单业务码和归属一致。"""
    status = response.status_code
    if 300 <= status < 400:
        raise DemoError("redirect", "模拟盘禁止重定向")
    try:
        data = response.json()
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise _failure("", status)
    code = data.get("code")
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{1,5}(?:_[0-9]{1,4})?", code):
        raise _failure("", status)
    rows = data.get("data")
    if client_id and code in ("0", "1", "2"):
        row = single(rows)
        if row.get("clOrdId") != client_id:
            raise DemoError("protocol", "模拟盘回执归属不符")
        detail = row.get("sCode")
        if not isinstance(detail, str) or not re.fullmatch(r"[0-9]{1,5}(?:_[0-9]{1,4})?", detail):
            raise DemoError("protocol", "模拟盘回执缺少有效的逐单结果")
        if detail != "0":
            raise _failure(detail, status)
    if status != 200 or code != "0":
        raise _failure(code, status)
    return objects(rows)


class _Reader(Reader):
    # OKX 对每个接口分别限速。按会话保守计数，不跨合约并发突发。
    _limits: ClassVar = {
        Endpoint.CONFIG: 5,
        Endpoint.BILLS: 5,
        Endpoint.TIME: 10,
        Endpoint.BALANCE: 10,
        Endpoint.POSITIONS: 10,
        Endpoint.PUBLIC: 20,
        Endpoint.PRODUCTS: 20,
        Endpoint.LEVERAGE: 20,
        Endpoint.ALGOS: 20,
    }

    def __init__(self, client, keys):
        super().__init__(client, keys)
        self._calls = defaultdict(deque)
        self._until = {}

    def throttle(self, route):
        # 本地窗口满时只等首次请求的名额。不重放服务端限频的请求。
        now = time.monotonic()
        if self._until.get(route, 0) > now:
            raise DemoError("rate_limit", "模拟盘接口仍在限频，请稍后核对")
        calls = self._calls[route]
        if len(calls) >= self._limits.get(route, 60):
            delay = calls.popleft() + (1 if route == Endpoint.BILLS else 2) - now
            if delay > 0:
                time.sleep(delay)
        calls.append(time.monotonic())

    def limited(self, route, response):
        retry = response.headers.get("Retry-After", "")
        seconds = int(retry) if re.fullmatch(r"[0-9]{1,8}", retry) else 2
        self._until[route] = time.monotonic() + max(2, seconds)

    def get(self, endpoint, **query):
        self.throttle(endpoint)
        return super().get(endpoint, **query)

    def _decode(self, response):
        try:
            return _rows(response)
        except DemoError as exc:
            if exc.kind == "rate_limit":
                self.limited(Endpoint(response.request.url.path.removeprefix("/api/v5/")), response)
            raise


def _environment():
    try:
        check_environment()
    except Rejected:
        raise DemoError("environment", "只允许使用固定的欧易全球站模拟环境") from None


def _transport_error(exc) -> DemoError:
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return DemoError("timeout", "模拟盘请求超时")
    return DemoError("network", "模拟盘连接中断，请核对网络")


def _operation(method):
    """在一个会话内串行校时、权限检查和取号。传输异常不得携带原请求离开此层。"""

    @wraps(method)
    def run(self, *args, **kwargs):
        with self._lock:
            try:
                _environment()
                if self._client.is_closed:
                    raise DemoError("paused", "模拟盘会话已关闭")
                return method(self, *args, **kwargs)
            except DemoError as exc:
                if exc.kind in {
                    "environment",
                    "permission",
                    "authentication",
                    "account",
                    "ip",
                    "clock",
                    "redirect",
                }:
                    self._running = self._verified = False
                raise
            except (httpx.HTTPError, OSError) as exc:
                raise _transport_error(exc) from None
            except Rejected as exc:
                raise DemoError("validation", str(exc)) from None
            except (ValueError, ArithmeticError, TypeError, KeyError):
                raise DemoError("protocol", "模拟盘数据格式或精度异常") from None

    return run


def _exchange_id(value) -> str:
    if not isinstance(value, str) or not re.fullmatch("[1-9][0-9]{0,31}", value):
        raise DemoError("protocol", "缺少有效的模拟盘回执编号")
    return value


def _filter(symbol: str | None) -> dict:
    return {} if symbol is None else {"instId": check_symbol(symbol)}


def _instrument(row: dict, symbol: str | None):
    actual = check_symbol(row.get("instId"))
    if row.get("instType") != "SWAP" or (symbol is not None and actual != symbol):
        raise DemoError("protocol", "模拟盘回报的合约或品种不符")


def _validate_body(body: dict) -> None:
    """只接受账本生成的首仓 IOC 附带止损和两种只减仓请求。"""
    fields = {"instId", "clOrdId", "tdMode", "posSide", "side", "ordType", "sz", "reduceOnly"}
    if not isinstance(body, dict) or not fields <= body.keys():
        raise Rejected("委托字段不完整")
    check_symbol(body["instId"])
    identifier(body["clOrdId"])
    number(body["sz"], positive=True)
    if (
        body["tdMode"] != "isolated"
        or body["posSide"] != "net"
        or body["side"] not in ("buy", "sell")
        or type(body["reduceOnly"]) is not bool
    ):
        raise Rejected("仅支持逐仓净持仓和明确的只减仓标志")
    if body["ordType"] == "ioc":
        fields.add("px")
        price = number(body.get("px"), positive=True)
    elif body["ordType"] != "market" or not body["reduceOnly"]:
        raise Rejected("首仓只支持 IOC，市价仅用于只减仓退出")
    if not body["reduceOnly"]:
        fields.add("attachAlgoOrds")
        stop = single(body.get("attachAlgoOrds"))
        trigger = number(stop.get("slTriggerPx"), positive=True)
        if stop != {
            "attachAlgoClOrdId": body["clOrdId"],
            "slTriggerPx": stop["slTriggerPx"],
            "slTriggerPxType": "mark",
            "slOrdPx": "-1",
        } or not (trigger < price if body["side"] == "buy" else trigger > price):
            raise Rejected("首仓必须附带方向、编号和标记价均正确的市价止损")
    if body.keys() != fields:
        raise Rejected("存在未获准的模拟委托字段")


class DemoAPI:
    """同步适配层，默认暂停。跨进程的唯一意图与执行权由运行层在提交前持久化。"""

    def __init__(self, keys: DemoKeys, *, transport: httpx.MockTransport | None = None):
        _environment()
        if not isinstance(keys, DemoKeys):
            raise DemoError("authentication", "缺少模拟专户凭证")
        self._lock = RLock()
        self._switch = Lock()
        self._generation = 0
        self._client = httpx.Client(timeout=10, transport=transport, follow_redirects=False)
        self._source = "okx_demo" if transport is None else "fixture"
        self._reader = _Reader(self._client, keys)
        self._running = self._verified = False
        self._submitted: dict[str, dict] = {}
        self._ids: dict[str, str] = {}
        self._owned: set[str] = set()
        self._cancels: set[str] = set()
        self._unknown = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self) -> None:
        self.pause()
        with self._lock:
            self._reader.keys = None
            self._verified = False
            self._client.close()

    def pause(self) -> None:
        # 暂停不能排在校时、服务器限频或合约复核后面。已进入网络的请求仍须核对。
        with self._switch:
            self._generation += 1
            self._running = False

    def _identity(self):
        self._verified = False
        try:
            self._reader.sync()
        except DemoError:
            raise
        except Rejected:
            raise DemoError("clock", "欧易服务器时间与本机时间无法核对") from None
        config = single(self._reader.get(Endpoint.CONFIG))
        try:
            trade = verify_config(config, self._reader.keys.uid)
        except Rejected as exc:
            kind = "permission" if "权限" in str(exc) else "account"
            raise DemoError(kind, str(exc)) from None
        if not trade:
            raise DemoError("permission", "模拟交易须同时具备读取与交易权限，禁止提币权限")
        self._verified = True

    def _ready(self):
        if self._verified:
            try:
                self._reader.server_ms()
                return
            except Rejected:
                pass  # 超过签名校时窗口，必须重新验证身份。
        self._identity()

    def _project(self, row: dict, allowed: str) -> dict:
        # 采集时间不可冒用作交易所的事件时间。来源只由适配层决定。
        return {
            **fields.select(row, allowed),
            "source": self._source,
            "observedAt": self._reader.server_ms(),
        }

    @_operation
    def verify(self) -> dict:
        """只读验证。返回摘要可用于本机配置界面，不返回身份、资产数值或密钥。"""
        self._identity()
        self.balance()
        return {
            "environment": "demo",
            "source": self._source,
            "verified": True,
            "trade_permission": True,
            "at_ms": self._reader.server_ms(),
        }

    @_operation
    def start(self) -> dict:
        with self._switch:
            self._running = False
            generation = self._generation
        result = self.verify()
        with self._switch:
            if generation != self._generation:
                raise DemoError("paused", "启动期间已暂停模拟会话")
            self._running = True
        return result

    @_operation
    def balance(self) -> dict:
        self._ready()
        row = single(self._reader.get(Endpoint.BALANCE))
        try:
            funds(row, self._reader.server_ms())
        except Rejected as exc:
            raise DemoError("balance", str(exc)) from None
        return {
            **self._project(row, fields.BALANCE),
            "details": [fields.select(single(row["details"]), fields.CURRENCY)],
        }

    @_operation
    def positions(self, symbol: str | None = None) -> list[dict]:
        query = _filter(symbol)
        self._ready()
        rows = objects(self._reader.get(Endpoint.POSITIONS, **query))
        net_positions(rows)
        for row in rows:
            _instrument(row, symbol)
        return [self._project(row, fields.POSITION) for row in rows]

    def _pending(self, symbol, endpoint, key, **query):
        query.update(_filter(symbol))
        self._ready()
        rows = all_pages(self._reader, endpoint, key, **query)
        for row in rows:
            _instrument(row, symbol)
        allowed = fields.STOP if endpoint == Endpoint.ALGOS else fields.ORDER
        return [self._project(row, allowed) for row in rows]

    @_operation
    def open_orders(self, symbol: str | None = None) -> list[dict]:
        return self._pending(symbol, Endpoint.ORDERS, "ordId")

    @_operation
    def stops(self, symbol: str | None = None) -> list[dict]:
        return self._pending(symbol, Endpoint.ALGOS, "algoId", ordType="conditional,oco")

    def _bind_id(self, client_id: str, oid: str):
        if self._ids.get(client_id, oid) != oid or any(
            value == oid and key != client_id for key, value in self._ids.items()
        ):
            raise DemoError("protocol", "交易所委托编号存在冲突")
        self._ids[client_id] = oid

    @_operation
    def order(self, symbol: str, client_id: str) -> dict:
        query = {"instId": check_symbol(symbol), "clOrdId": identifier(client_id)}
        self._ready()
        row = single(self._reader.get(Endpoint.ORDER, **query))
        _instrument(row, symbol)
        oid = _exchange_id(row.get("ordId"))
        if (
            row.get("clOrdId") != client_id
            or row.get("tdMode") != "isolated"
            or row.get("posSide") != "net"
            or row.get("side") not in ("buy", "sell")
            or row.get("reduceOnly") not in ("true", "false")
            or row.get("ordType") not in ("market", "ioc")
        ):
            raise DemoError("protocol", "查询的委托归属、模式或方向不符")
        state = row.get("state")
        quantity = number(row.get("sz"), positive=True)
        cumulative = number(row.get("accFillSz"))
        if (
            state not in ("live", "partially_filled", "filled", "canceled", "mmp_canceled")
            or cumulative > quantity
            or (state == "filled") != (cumulative == quantity)
            or (state == "live" and cumulative)
            or (state == "partially_filled" and not cumulative)
        ):
            raise DemoError("protocol", "模拟委托状态与累计成交不符")
        prior = self._submitted.get(client_id)
        if prior and (
            any(prior[key] != row[key] for key in ("instId", "ordType", "side"))
            or quantity != Decimal(prior["sz"])
            or str(prior["reduceOnly"]).lower() != row["reduceOnly"]
            or ("px" in prior and Decimal(prior["px"]) != number(row.get("px"), positive=True))
        ):
            raise DemoError("protocol", "查询结果与原始委托不符")
        result = self._project(row, fields.ORDER)
        self._bind_id(client_id, oid)
        return result

    @_operation
    def fills(self, symbol: str, order_id: str | None = None) -> list[dict]:
        query = {"instId": check_symbol(symbol), "instType": "SWAP"}
        if order_id is not None:
            query["ordId"] = _exchange_id(order_id)
        self._ready()
        rows = all_pages(self._reader, Endpoint.FILLS, "billId", **query)
        found = {}
        known = {oid: key for key, oid in self._ids.items()}
        for row in rows:
            _instrument(row, symbol)
            oid = _exchange_id(row.get("ordId"))
            tid = _exchange_id(row.get("tradeId"))
            if (
                (order_id is not None and order_id != oid)
                or (oid in known and row.get("clOrdId") != known[oid])
                or self._ids.get(row.get("clOrdId"), oid) != oid
                or row.get("posSide") != "net"
                or row.get("side") not in ("buy", "sell")
                or row.get("feeCcy") != "USDT"
            ):
                raise DemoError("protocol", "模拟成交的归属、方向或费用币种异常")
            timestamp(row.get("fillTime"))
            number(row.get("fillPx"), positive=True)
            number(row.get("fillSz"), positive=True)
            number(row.get("fee"), signed=True)
            if row.get("fillPnl") not in (None, ""):
                number(row["fillPnl"], signed=True)
            if found.setdefault(tid, row) != row:
                raise DemoError("protocol", "同一合约的成交编号存在冲突")
        ordered = sorted(found.values(), key=lambda r: (int(r["fillTime"]), int(r["tradeId"])))
        return [self._project(row, fields.FILL) for row in ordered]

    @_operation
    def funding(self, symbol: str, begin_ms: int, end_ms: int | None = None) -> list[dict]:
        """近七天专户逐笔资金费。与公开资金费率、持仓累计资金费分开取证。"""
        check_symbol(symbol)
        self._ready()
        now = self._reader.server_ms()
        if end_ms is None:
            end_ms = now
        if (
            type(begin_ms) is not int
            or type(end_ms) is not int
            or not now - 7 * 86_400_000 < begin_ms <= end_ms <= now
        ):
            raise Rejected("资金费账单只接受近七天内的 UTC 毫秒区间")
        found = {}
        for subtype in ("173", "174"):
            rows = all_pages(
                self._reader,
                Endpoint.BILLS,
                "billId",
                instType="SWAP",
                instId=symbol,
                ccy="USDT",
                mgnMode="isolated",
                subType=subtype,
                begin=str(begin_ms),
                end=str(end_ms),
            )
            for row in rows:
                _instrument(row, symbol)
                bill = _exchange_id(row.get("billId"))
                if (
                    row.get("subType") != subtype
                    or row.get("ccy") != "USDT"
                    or row.get("mgnMode") != "isolated"
                    or not begin_ms <= timestamp(row.get("ts")) <= end_ms
                    or bill in found
                ):
                    raise DemoError("protocol", "模拟资金费账单归属、时间或编号冲突")
                record = self._project(row, fields.FUNDING)
                # 不转出原始账单号。只提供可跨页、跨次核对的事件编号。
                record["fundingId"] = sha256(f"autosali/demo/{symbol}/{bill}".encode()).hexdigest()
                amount = record.pop("pnl", None)
                if amount is not None:
                    value = number(amount, signed=True)
                    if (subtype == "173" and value > 0) or (subtype == "174" and value < 0):
                        raise DemoError("protocol", "资金费方向与金额冲突")
                record["fundingFee"] = amount
                found[bill] = record
        return sorted(found.values(), key=lambda r: (int(r["ts"]), r["fundingId"]))

    def _check_entry(self, body: dict):
        """发出新增委托前复核当前合约和账户，不改动任何交易所设置。"""
        if self._unknown:
            raise DemoError("unknown", "存在未核实委托，暂停新增风险", unknown=True)
        self.verify()
        symbol = body["instId"]
        query = {"instType": "SWAP", "instId": symbol}
        at = self._reader.server_ms()
        public = catalog(self._reader.get(Endpoint.PUBLIC, **query), at)
        account = catalog(self._reader.get(Endpoint.PRODUCTS, **query), at)
        result = intersection(public, account, set(banned_at(at) | quarantined(at)))
        product = result.products.get(symbol)
        if product is None:
            raise Rejected("模拟专户和公开合约资格不符或存在下架风险")
        leverage = single(self._reader.get(Endpoint.LEVERAGE, instId=symbol, mgnMode="isolated"))
        if (
            leverage.get("instId") != symbol
            or leverage.get("posSide") != "net"
            or leverage.get("mgnMode") != "isolated"
            or not 1 <= number(leverage.get("lever"), positive=True) <= product.max_leverage
        ):
            raise Rejected("无法核实模拟专户逐仓净持仓杠杆")
        size = Decimal(body["sz"])
        stop = Decimal(body["attachAlgoOrds"][0]["slTriggerPx"])
        if (
            size < product.minimum
            or size % product.lot
            or stop % product.tick
            or Decimal(body["px"]) % product.tick
        ):
            raise Rejected("模拟委托或止损与合约规格不符")
        if net_positions(self.positions(symbol)) or self.open_orders(symbol) or self.stops(symbol):
            raise Rejected("该合约仍有持仓、委托或策略单，禁止新增")

    def _check_exit(self, body: dict):
        self._identity()
        symbol = body["instId"]
        net = net_positions(self.positions(symbol)).get(symbol, Decimal(0))
        if not net or (net > 0) != (body["side"] == "sell") or Decimal(body["sz"]) > abs(net):
            raise Rejected("只减仓方向或张数与实际余仓不符")

    def _collect(self, symbol: str, client_id: str) -> Evidence:
        """查询缺失不等于零成交。即使没查到订单，也按合约查成交和实仓。"""
        evidence = Evidence()
        for name, operation in (
            ("order", lambda: self.order(symbol, client_id)),
            ("fills", lambda: self.fills(symbol, self._ids.get(client_id))),
            ("positions", lambda: self.positions(symbol)),
            ("open_orders", lambda: self.open_orders(symbol)),
            ("stops", lambda: self.stops(symbol)),
        ):
            try:
                setattr(evidence, name, operation())
            except DemoError as exc:
                if not self._verified or exc.kind == "rate_limit":
                    break
        if evidence.fills is not None:
            # 未拿到 ordId 时成交接口只能按合约查，不能把同合约其他单的成交归给本次意图。
            evidence.fills = [row for row in evidence.fills if row.get("clOrdId") == client_id]
        return evidence

    def _submit(self, body: dict, *, cancel: bool) -> dict:
        symbol, client_id = body["instId"], body["clOrdId"]
        target = "/api/v5/trade/cancel-order" if cancel else "/api/v5/trade/order"
        self._reader.throttle(target)
        _environment()
        content = json.dumps(body, separators=(",", ":"), allow_nan=False).encode("ascii")
        stamp = iso_utc(self._reader.server_ms())
        keys = self._reader.keys
        request = httpx.Request(
            "POST",
            ORIGIN + target,
            content=content,
            headers={
                "x-simulated-trading": "1",
                "Content-Type": "application/json",
                "OK-ACCESS-KEY": keys.key,
                "OK-ACCESS-PASSPHRASE": keys.passphrase,
                "OK-ACCESS-TIMESTAMP": stamp,
                "OK-ACCESS-SIGN": keys.signature(stamp, target.encode("ascii"), body=content),
            },
        )
        with self._switch:
            if not self._running or not self._verified:
                raise DemoError("paused", "请先手动启动已验证的模拟会话")
            if cancel:
                self._cancels.add(client_id)
            else:
                self._submitted[client_id] = body
        try:
            response = self._client.send(request, auth=None, follow_redirects=False)
            row = single(_rows(response, client_id))
            oid = _exchange_id(row.get("ordId"))
            receipt = self._project(row, fields.ACK)
            self._bind_id(client_id, oid)
            if not cancel:
                self._owned.add(client_id)
            return receipt
        except (httpx.HTTPError, OSError) as exc:
            error = _transport_error(exc)
        except DemoError as exc:
            if exc.kind == "rate_limit":
                self._reader.limited(target, response)
            if exc.kind in {
                "authentication",
                "permission",
                "ip",
                "clock",
                "environment",
                "rejected",
                "rate_limit",
            }:
                raise
            error = exc
        except (Rejected, TypeError, KeyError):
            error = DemoError("protocol", "未取得唯一有效回执")
        self._unknown = True
        unknown = DemoError(
            error.kind, f"{error}，委托结果待核对，禁止重发", code=error.code, unknown=True
        )
        if error.kind != "redirect":
            unknown.evidence = self._collect(symbol, client_id)
            if not cancel and error.kind in ("timeout", "network") and unknown.evidence.order:
                self._owned.add(client_id)
        raise unknown from None

    @_operation
    def place(self, body: dict) -> dict:
        if not self._running:
            raise DemoError("paused", "请先手动启动模拟会话")
        # 固定本次快照，避免其他线程在校验或网络查询期间改变已核实的报文。
        body = json.loads(json.dumps(body, allow_nan=False))
        _validate_body(body)
        client_id = body["clOrdId"]
        if client_id in self._submitted or client_id in self._ids:
            raise DemoError("duplicate", "委托已登记，请查询原单，禁止重复提交", unknown=True)
        if body["reduceOnly"]:
            self._check_exit(body)
        else:
            self._check_entry(body)
        return self._submit(body, cancel=False)

    @_operation
    def cancel(self, symbol: str, client_id: str) -> dict:
        if not self._running:
            raise DemoError("paused", "请先手动启动模拟会话")
        body = {"instId": check_symbol(symbol), "clOrdId": identifier(client_id)}
        if client_id not in self._owned or self._submitted[client_id]["instId"] != symbol:
            raise Rejected("只允许撤销本模拟会话提交的普通委托")
        if client_id in self._cancels:
            raise DemoError("duplicate", "已请求撤单，请查询终态", unknown=True)
        self._identity()
        current = self.order(symbol, client_id)
        if current["state"] not in ("live", "partially_filled"):
            raise Rejected("委托已结束，无需撤单")
        # OKX 优先按 ordId 撤单，防止客户端号在查询后被复用而误撤其他委托。
        body["ordId"] = current["ordId"]
        return self._submit(body, cancel=True)
