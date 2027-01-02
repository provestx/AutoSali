"""OKX 全球站模拟交易。启动、受理、成交与保护核验相互独立。"""

import json
import re
import time
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from functools import wraps
from hashlib import sha256
from threading import Lock, RLock
from typing import ClassVar
from uuid import uuid4

import httpx

from . import demo_fields as fields
from . import entry_checks, protection_history
from .account import ALGO_TYPES, AccountCheck, funds, overview, usdt_detail, verify_config
from .bills import BillCheck, breakdown
from .contracts import identifier, order_shape
from .demo_clock import ExchangeTime
from .notices import banned_at
from .products import catalog, intersection
from .reconcile import all_pages
from .reconcile import positions as net_positions
from .reviews import quarantined
from .wire import (
    ORIGIN,
    DemoKeys,
    DemoLookup,
    Endpoint,
    Reader,
    Rejected,
    check_environment,
    check_symbol,
    iso_utc,
    now_ms,
    number,
    objects,
    single,
    timestamp,
)


class DemoError(Rejected):
    """只允许本地诊断和格式已核实的错误码，禁止拼入第三方异常、响应及账户字段。"""

    def __init__(
        self, kind: str, message: str | AccountCheck, *, code: str = "", unknown: bool = False
    ):
        super().__init__(str(message))
        self.diagnostic = message.diagnostic if isinstance(message, AccountCheck) else None
        self.kind = kind
        self.code = code
        self.unknown = unknown
        self.evidence: Evidence | None = None


class EntryCheck(DemoError):
    """仅在传输前由本机明确判定，不能用错误正文或 HTTP 200 判断。"""

    def __init__(self, check):
        super().__init__("validation", entry_checks.CHECKS[check])
        self.diagnostic = check
        # 预算/截止时刻等本地判定不能借用最后一个成功读取的保护单请求。
        self.demo_trace = ("LOCAL", uuid4().hex, None)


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
        error = DemoError("clock", "交易所拒绝签名时间，需重新核验连接", code=code)
        error.diagnostic = "clock_auth"
        return error
    if code in ("50110", "50121"):
        return DemoError("ip", "请核对模拟盘 API 的 IP 白名单与网络", code=code)
    if code in ("50030", "50120", "50123") or status == 403:
        return DemoError("permission", "模拟专户权限不足", code=code)
    if code.startswith("501") or status == 401:
        return DemoError("authentication", "模拟专户签名或身份验证失败", code=code)
    # 明确的业务码优先于泛化 HTTP 状态。写入途中的超时或服务异常仍走未知结果核对。
    if code in ("50017", "50019", "50020", "50022", "50023", "51024"):
        error = DemoError("account", "模拟专户或持仓受限，须手动复核", code=code)
        error.diagnostic = "account_restricted"
        return error
    if code == "51290":
        error = DemoError("network", "欧易策略引擎升级中", code=code)
        error.diagnostic = "engine_upgrade"
        return error
    if code in ("50004", "51054", "51149", "51412"):
        return DemoError("timeout", "模拟盘请求超时", code=code)
    if code in ("50011", "50040", "50061") or status == 429:
        return DemoError("rate_limit", "欧易请求限频，请稍后核对", code=code)
    if status in (408, 504):
        return DemoError("timeout", "模拟盘请求超时", code=code)
    if code == "51603":
        return DemoError("not_found", "暂未查到该委托，不能据此补单", code=code)
    if code == "51016":
        return DemoError("duplicate", "客户端委托号已存在，请核对原单", code=code)
    if status >= 500 or code in ("50001", "50013", "50026", "50046"):
        return DemoError("network", "模拟盘服务暂不可用", code=code)
    # V5 单笔委托。只有已核对的明确拒绝可释放预占。不能从号段猜测新码。
    if code in {
        "51000",
        "51001",
        "51004",
        "51006",
        "51007",
        "51008",
        "51020",
        "51100",
        "51101",
        "51121",
        "51131",
    }:
        return DemoError("rejected", "欧易拒绝了模拟盘请求", code=code)
    return DemoError("protocol", "模拟盘响应无法核实", code=code)


def _rows(response: httpx.Response, client_id: str = "") -> list[dict]:
    """HTTP 失败时也需识别环境错配。单笔写入还需逐单业务码和归属一致。"""
    if response.headers.get("x-simulated-trading", "1") != "1":
        raise DemoError("environment", "服务器响应与模拟环境不匹配")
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


def sample_retry(exc):
    return (
        isinstance(exc, DemoError)
        and not exc.unknown
        and not exc.code
        and exc.kind == "clock"
        and exc.diagnostic in ("clock_rtt", "clock_expired", "clock_jump", "clock_consensus")
    )


def clock_error(check, *, rtt=None, offset=None, age=None):
    error = DemoError("clock", "校时样本未通过核验")
    error.diagnostic = check
    error.clock_values = {"faultRttMs": rtt, "faultOffsetMs": offset, "faultSampleAgeMs": age}
    return error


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
        Endpoint.CANDLES: 18,
        Endpoint.TICKERS: 18,
        Endpoint.FEES: 5,
        Endpoint.TIERS: 10,
        Endpoint.MARK: 10,
        Endpoint.BOOK: 20,
        Endpoint.LEVERAGE: 20,
        Endpoint.ALGOS: 20,
        Endpoint.HISTORY: 40,
    }

    def __init__(self, client, keys):
        super().__init__(client, keys)
        self._calls = defaultdict(deque)
        self._until = {}
        self.receipt_pages = None
        self.algo_pages = None

        self.clock = ExchangeTime(lambda: now_ms(), clock_error)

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

    def _read_request(self, endpoint, **query):
        request = super()._read_request(endpoint, **query)
        if self.receipt_pages is not None and endpoint in (Endpoint.ORDER, Endpoint.FILLS):
            request.extensions["timeout"] = httpx.Timeout(2.5).as_dict()
        return request

    def get(self, endpoint, **query):
        self.trace = (endpoint.name, uuid4().hex, None)
        pages = self.algo_pages if endpoint == Endpoint.ALGOS else self.receipt_pages
        if pages:
            entry = pages.pop((endpoint, frozenset(query.items())), None)
            if entry is not None:
                self.trace, rows = entry
                if isinstance(rows, DemoError):
                    raise rows
                return rows
        self.throttle(endpoint)
        return super().get(endpoint, **query)

    def _decode(self, response):
        if getattr(self, "trace", None):
            self.trace = (*self.trace[:2], response.status_code)
        # 行情为九字符串数组，私有回执始终要求字典。公开成交线不借用私有解码规则。
        try:
            if (
                response.request.url.path == "/api/v5/market/history-candles"
                and response.status_code == 200
            ):
                if response.headers.get("x-simulated-trading", "1") != "1":
                    raise DemoError("environment", "服务器响应与模拟环境不匹配")
                # HTTP 200 也可能带限频或环境错误码。沿用模拟适配器的错误分类及退避。
                envelope = response.json()
                if isinstance(envelope, dict) and envelope.get("code") == "0":
                    return super()._decode(response)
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


def resolve_main(lookup: DemoLookup, *, transport: httpx.MockTransport | None = None) -> DemoKeys:
    """只读签名查询。仅普通模拟账户可省略 UID，由保存流程再按绑定身份独立复核。"""
    _environment()
    try:
        with httpx.Client(
            timeout=10, transport=transport, follow_redirects=False, trust_env=False
        ) as client:
            reader = _Reader(client, lookup)
            reader.sync()
            config = single(reader.get(Endpoint.CONFIG))
            uid = config.get("uid")
            if config.get("type") != "0":
                raise AccountCheck("account_type")
            if not verify_config(config, uid):
                raise DemoError("permission", "模拟交易须具备读取和交易权限")
            return DemoKeys(uid, lookup.key, lookup.secret, lookup.passphrase)
    except DemoError:
        raise
    except (httpx.HTTPError, OSError) as exc:
        raise _transport_error(exc) from None
    except Rejected as exc:
        kind = "permission" if "权限" in str(exc) else "account"
        raise DemoError(kind, exc if isinstance(exc, AccountCheck) else str(exc)) from None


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
                if sample_retry(exc):
                    # 原授权只用于复核。丢弃失效样本，下次私有请求必须重新校时、验身份。
                    self._verified = False
                    self._reader._offset = None
                elif exc.kind in {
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
            except AccountCheck as exc:
                raise DemoError("validation", exc) from None
            except Rejected as exc:
                raise DemoError("validation", str(exc)) from None
            except (ValueError, ArithmeticError, TypeError, KeyError):
                raise DemoError("protocol", "模拟盘数据格式或精度异常") from None

    @wraps(method)
    def traced(self, *args, **kwargs):
        with self._lock:
            self._reader.trace = None
            try:
                return run(self, *args, **kwargs)
            except DemoError as exc:
                if self._reader.trace and not hasattr(exc, "demo_trace"):
                    exc.demo_trace = self._reader.trace
                raise

    return traced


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
        self._exits_only = False
        self._client = httpx.Client(
            timeout=10, transport=transport, follow_redirects=False, trust_env=False
        )
        self._mock_transport = transport
        self._source = "okx_demo" if transport is None else "fixture"
        self._reader = _Reader(self._client, keys)
        self._running = self._verified = False
        self._submitted: dict[str, dict] = {}
        self._last_dispatch = None
        self._ids: dict[str, str] = {}
        self._owned: set[str] = set()
        self._cancels: set[str] = set()
        self._unknown = False
        self._unresolved_ids = set()
        self._scan_products = {}
        self._target_percent = 0
        self.features = None
        self.sizing = {}
        self._strategy = None
        self._fifteen = None
        self._write_hold = False
        self._approved_entry = None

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

    def suspend_writes(self):
        with self._switch:
            if not self._running or self._unknown:
                return None
            self._write_hold = True
            self._approved_entry = None
            return self._generation

    def resume_checks(self, generation, strategy, closing):
        """只允许本进程的超时复核继续。写入闸仍闭合，任何额外暂停都会改变代次。"""
        with self._switch:
            if (
                self._running
                or not self._write_hold
                or self._unknown
                or self._unresolved_ids
                or self._generation != generation
                or self._strategy is not strategy
                or self._exits_only != closing
            ):
                return False
            self._running = True
            return True

    def release_writes(self, generation, strategy, closing):
        with self._switch:
            if (
                not self._write_hold
                or not self._running
                or not self._verified
                or self._unknown
                or self._generation != generation
                or self._strategy is not strategy
                or self._exits_only != closing
            ):
                return False
            self._write_hold = False
            return True

    def finish(self):
        # 与发出写入前的最终判定共用闸门，不等正在进行的只读请求。
        with self._switch:
            self._exits_only = True

    def account_clock(self):
        return self._reader.server_ms()

    def timeline_ms(self):
        # 允许故障发生后记录重试经过时间，不作为签名或授权证明。
        return self._reader.clock.timeline()

    def _sync_clock(self):
        # 一次快速复核不会延长旧锚寿命。为只读往返及限速等待预留时间。
        clock = self._reader.clock
        if clock.anchor and clock.age_ms() >= 40_000:
            clock.valid = False
        sample = self._reader.sync()
        return min(sample, self.account_clock())

    def _identity(self):
        self._verified = False
        self._sync_clock()
        rows = self._reader.get(Endpoint.CONFIG)
        try:
            config = single(rows)
            trade = verify_config(config, self._reader.keys.uid)
        except Rejected as exc:
            kind = "permission" if "权限" in str(exc) else "account"
            raise DemoError(kind, exc if isinstance(exc, AccountCheck) else str(exc)) from None
        if not trade:
            raise DemoError("permission", "模拟交易须同时具备读取与交易权限，禁止提币权限")
        self._verified = True

    def _ready(self):
        if self._verified and time.monotonic() - self._reader._synced_at < 50:
            try:
                self._reader.server_ms()
                if self._reader.clock.age_ms() < 40_000:
                    return
            except DemoError as exc:
                if not sample_retry(exc):
                    raise
                # 新读操作开始前允许重新校时并确认身份。传输中的写操作绝不重试。
                self._reader.clock.valid = False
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

    def isolated_pair(self, run):
        from ..demo_pair import PairRun

        return (
            type(run) is PairRun
            and run.api is self
            and (getattr(run, "exploration", None) is not None or getattr(run, "bounded", None) is not None)
            and self._source == "fixture"
            and type(self._mock_transport) is httpx.MockTransport
            and self._client._transport is self._mock_transport
        )

    def _fixture_run(self, run):
        if self._source != "fixture" or type(self._mock_transport) is not httpx.MockTransport:
            return False
        from ..explore_fixture import FixtureRun

        return (
            type(run) is FixtureRun
            and run.api is self
            and self._client._transport is self._mock_transport
        )

    @_operation
    def start(self, *, strategy=None, target_percent=0, public_input=False, fifteen=None) -> dict:
        from .features import Features

        if fifteen is not None:
            from ..demo_fifteen import Run, options
            from ..demo_pair import PairRun

            if (
                (type(fifteen) not in (Run, PairRun) and not self._fixture_run(fifteen))
                or (
                    type(fifteen) is PairRun
                    and (
                        (self._source != "okx_demo" and not self.isolated_pair(fifteen))
                        or not fifteen.authorized(self, target_percent)
                    )
                )
                or not public_input
                or strategy is not None
                or fifteen.settings != options(fifteen.mode, target_percent)
            ):
                raise Rejected("15 分钟独立模拟授权不符")
        if type(public_input) is not bool:
            raise Rejected("行情来源异常")
        from ..demo_experiment_risk import FULL, TARGETS

        if type(target_percent) is not int or target_percent not in (*TARGETS, FULL):
            raise Rejected("资金预算未核实")
        from ..strategies.contract import FrozenStrategy

        if strategy is not None and type(strategy) is not FrozenStrategy:
            raise Rejected("策略授权类型不符")
        with self._switch:
            self._running = False
            generation = self._generation
        result = self.verify()
        with self._switch:
            if generation != self._generation:
                raise DemoError("paused", "启动期间已暂停模拟会话")
            self.features = (
                Features(self._mock_transport, clock=self._reader.clock) if public_input else None
            )
            self._target_percent = target_percent
            self._strategy = strategy
            self._fifteen = fifteen
            self._write_hold = False
            self._running = True
            self._exits_only = False
        return result

    def balance_overview(self):
        return self.balance(include_assets=True)

    @_operation
    def balance(self, *, include_assets=False) -> dict:
        self._ready()
        rows = self._reader.get(Endpoint.BALANCE)
        try:
            row = single(rows)
            at = self.account_clock()
            try:
                detail = usdt_detail(row, at)
            except AccountCheck as exc:
                # uTime 是最后更新时刻。只按重新取得的交易所样本复核，不向未来挪动截止时间。
                if not exc.diagnostic.endswith(("_ahead", "_future")):
                    raise
                trace = self._reader.trace
                at = self._sync_clock()
                self._reader.trace = trace
                detail = usdt_detail(row, at)
            funds({"details": [detail]}, at)
            return {
                **self._project(row, fields.BALANCE),
                **({"assetOverview": overview(row)} if include_assets else {}),
                "details": [fields.select(detail, fields.CURRENCY)],
            }
        except DemoError:
            raise
        except Rejected as exc:
            raise DemoError("balance", exc if isinstance(exc, AccountCheck) else str(exc)) from None

    @_operation
    def positions(self, symbol: str | None = None) -> list[dict]:
        query = _filter(symbol)
        self._ready()
        try:
            return self._read_positions(symbol, query)
        except DemoError as exc:
            if not sample_retry(exc) or exc.diagnostic != "clock_expired":
                raise
            # 丢弃失效时间下的整个读结果。只允许重读持仓，不重放任何写操作。
            self._reader.clock.valid = False
            self._identity()
            return self._read_positions(symbol, query)

    def _read_positions(self, symbol, query):
        rows = objects(self._reader.get(Endpoint.POSITIONS, **query))
        net_positions(rows)
        latest = max(
            (
                timestamp(row["uTime"])
                for row in rows
                if row.get("uTime") and number(row["pos"], signed=True)
            ),
            default=0,
        )
        cutoff = self._response_clock(latest)
        if latest > cutoff:
            code = "time_position_future" if latest - cutoff > 1000 else "time_position_ahead"
            raise DemoError("balance", AccountCheck(code))
        for row in rows:
            _instrument(row, symbol)
        result = []
        for row in rows:
            projected = self._project(row, fields.POSITION)
            if row.get("notionalUsd") not in (None, ""):
                try:
                    projected["notionalUsd"] = format(
                        abs(number(row["notionalUsd"], signed=True)), "f"
                    )
                except Rejected:
                    pass  # 展示估值未知，不影响逐仓保护核验。
            result.append(projected)
        return result

    def _response_clock(self, latest):
        # 请求返回后采样。过期偏移不能作未来判决，重校一次，以实测交易所时刻为上限。
        at = self.account_clock()
        if latest > at:
            trace = self._reader.trace
            at = self._sync_clock()
            self._reader.trace = trace
        return at

    @_operation
    def receipt_clock(self, detail, fills):
        stamps = [timestamp(r["fillTime"]) for r in fills]
        if detail.get("uTime"):
            stamps.append(timestamp(detail["uTime"]))
        return self._response_clock(max(stamps, default=0))

    def _pending(self, symbol, endpoint, key, **query):
        query.update(_filter(symbol))
        self._ready()
        try:
            rows = all_pages(self._reader, endpoint, key, **query)
        except (AccountCheck, DemoError):
            raise
        except Rejected:
            if endpoint == Endpoint.ALGOS:
                raise AccountCheck("algo_rows") from None
            raise
        for row in rows:
            try:
                _instrument(row, symbol)
            except DemoError:
                raise
            except Rejected:
                if endpoint == Endpoint.ALGOS:
                    raise AccountCheck("algo_instid") from None
                raise
        try:
            latest = max((timestamp(r["uTime"]) for r in rows if r.get("uTime")), default=0)
        except Rejected:
            if endpoint == Endpoint.ALGOS:
                raise AccountCheck("algo_utime") from None
            raise
        if latest:
            cutoff = self._response_clock(latest)
            if latest > cutoff:
                code = "time_pending_future" if latest - cutoff > 1000 else "time_pending_ahead"
                raise DemoError("balance", AccountCheck(code))
        allowed = fields.STOP if endpoint == Endpoint.ALGOS else fields.ORDER
        return [self._project(row, allowed) for row in rows]

    @_operation
    def open_orders(self, symbol: str | None = None) -> list[dict]:
        return self._pending(symbol, Endpoint.ORDERS, "ordId")

    @_operation
    def stops(self, symbol: str | None = None) -> list[dict]:
        found = {}
        self._ready()
        # 所有类型仍须逐项通过。首页只供本次调用消费，翻页和冲突核验走原路径。
        # 按 4 + 3 分组，避免排队等待上一批后使用旧签名。失败绝不复用或补成空列表。
        for start in range(0, len(ALGO_TYPES), 4):
            kinds = ALGO_TYPES[start : start + 4]
            try:
                if symbol is None:
                    queries = [(Endpoint.ALGOS, {"ordType": k, "limit": "100"}) for k in kinds]
                    self._reader.algo_pages = self._read_heads(queries, workers=4)
                for kind in kinds:
                    for row in self._pending(symbol, Endpoint.ALGOS, "algoId", ordType=kind):
                        key = row["algoId"]
                        if key in found and any(
                            found[key].get(k) != v for k, v in row.items() if k != "observedAt"
                        ):
                            raise DemoError("protocol", AccountCheck("algo_conflict"))
                        found[key] = row
            finally:
                self._reader.algo_pages = None
        return list(found.values())

    @_operation
    def session_bills(self, begin_ms: int, end_ms: int) -> dict:
        """只汇总模拟交易账户账单。净转入、交易费及资金费分别保留符号。"""
        self._ready()
        self._reader.trace = None
        try:
            self._bill_match = None
            evidence = {"trades": {}, "funding": {}, "bad": set()}
            totals = breakdown(self._reader, begin_ms, end_ms, evidence=evidence)
            self._bill_match = evidence
            return {"source": self._source, **totals}
        except BillCheck as exc:
            error = DemoError("validation", str(exc))
            error.diagnostic = exc.diagnostic
            error.bill_type = exc.bill_type
            error.bill_subtype = exc.bill_subtype
            raise error from None
        except DemoError as exc:
            if exc.kind == "protocol":
                exc.diagnostic = "bill_data"
            raise
        except Rejected:
            _environment()
            error = DemoError("validation", "账单请求未通过核验")
            error.diagnostic = (
                "bill_data" if self._reader.trace and self._reader.trace[2] else "bill_clock"
            )
            raise error from None

    def _bind_id(self, client_id: str, oid: str):
        if self._ids.get(client_id, oid) != oid or any(
            value == oid and key != client_id for key, value in self._ids.items()
        ):
            raise DemoError("protocol", "交易所委托编号存在冲突")
        self._ids[client_id] = oid

    @_operation
    def order(self, symbol: str, client_id: str, *, exchange_id=None) -> dict:
        query = {"instId": check_symbol(symbol), "clOrdId": identifier(client_id)}
        if exchange_id is not None:
            query["ordId"] = _exchange_id(exchange_id)
        self._ready()
        matches = self._reader.get(Endpoint.ORDER, **query)
        if matches == []:
            raise DemoError("not_found", "原委托暂未返回，须按原号复核")
        return self._checked_order(single(matches), symbol, client_id, exchange_id)

    def _checked_order(self, row, symbol, client_id, exchange_id):
        _instrument(row, symbol)
        oid = _exchange_id(row.get("ordId"))
        if (
            row.get("clOrdId") != client_id
            or (exchange_id is not None and oid != exchange_id)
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
    def closed_orders(self, symbol, begin):
        """模拟盘七日历史，按 cTime 和原合约筛选。缺行不能证明从未提交。"""
        self._ready()
        end = self.account_clock()
        if type(begin) is not int or not 0 <= end - begin < 7 * 86_400_000:
            raise Rejected("超出近期委托覆盖范围")
        rows = all_pages(
            self._reader,
            Endpoint.HISTORY,
            "ordId",
            max_pages=10,
            instType="SWAP",
            instId=check_symbol(symbol),
            begin=str(begin),
            end=str(end),
        )
        result = []
        for row in rows:
            _instrument(row, symbol)
            _exchange_id(row.get("ordId"))
            if not (
                row.get("state") in ("filled", "canceled", "mmp_canceled")
                and begin
                <= timestamp(row.get("cTime"))
                <= timestamp(row.get("uTime"))
                <= self.account_clock()
            ):
                raise Rejected("历史委托终态或时间不符")
            record = self._project(row, fields.ORDER + " tradeId fillTime fillPx fillSz")
            record["ordinary"] = row.get("category") == "normal" and not any(
                row.get(k) for k in ("algoId", "algoClOrdId", "attachAlgoClOrdId")
            )
            result.append(record)
        return result

    @_operation
    def historical_order(self, symbol, client_id, begin, exchange_id=None):
        rows = self.closed_orders(symbol, begin)
        matches = [
            r
            for r in rows
            if r.get("clOrdId") == client_id or (exchange_id and r["ordId"] == exchange_id)
        ]
        if not matches:
            return None
        return self._checked_order(single(matches), symbol, client_id, exchange_id)

    @_operation
    def fills(self, symbol: str, order_id: str | None = None, *, since=None) -> list[dict]:
        query = {"instId": check_symbol(symbol), "instType": "SWAP"}
        if order_id is not None:
            query["ordId"] = _exchange_id(order_id)
        self._ready()
        if since is not None:
            if type(since) is not int or not 0 <= self.account_clock() - since < 3 * 86_400_000:
                raise Rejected("超出近期成交覆盖范围")
            query["begin"] = str(since)
        rows = all_pages(
            self._reader,
            Endpoint.FILLS,
            "billId",
            max_pages=10 if since is not None else None,
            **query,
        )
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
        result = [self._project(row, fields.FILL) for row in ordered]
        if since is not None:
            for item, row in zip(result, ordered, strict=True):
                # OKX subType 是交易类型。execType 只表示流动性角色。
                subtype = row.get("subType")
                item["subType"] = (
                    None
                    if subtype in ("", None)
                    else subtype
                    if subtype in ("1", "2", "3", "4", "5", "6")
                    else "other"
                )
        recorder = getattr(self, "_research_record", None)
        if recorder is not None:
            for row in ordered:
                if row.get("execType") in ("M", "T"):
                    recorder.enqueue("liquidity", symbol, row["tradeId"], row["execType"])
        return result

    @_operation
    def protective_fills(self, holding):
        """空仓只触发只读对账。原保护、子单和全部成交都能对应时才解除余仓标记。"""
        self._ready()
        order, fills = protection_history.prove(
            holding, self._reader, self.fills, self._ids.values()
        )
        return self._project(order, fields.ORDER), fills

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

    def _risk_slots(self):
        if self._strategy:
            return self._strategy.risk_slots
        return self._fifteen.seats if self._fifteen else 1

    def _inventory_window(self):
        from ..demo_pair import PairRun

        return (
            getattr(self._fifteen, "exploration", None) if type(self._fifteen) is PairRun else None
        )

    def _increase(self, symbol, book):
        w = self._inventory_window()
        if not w or not w.adds or symbol not in book:
            return False
        orders = self._fifteen.orders
        leg = book[symbol]
        return (
            leg.get("inventoryPin") == w.pin
            and leg.get("adds", 0) < w.adds
            and not leg.get("partialEntry")
            and leg.get("lastIncrease", orders._last) < orders._last
            and leg.get("lastTarget") == orders._last
            and symbol in orders.caps
            and orders.round.decisions[symbol].intent.action == "add"
        )

    def _entry_cap(self, symbol, account, book, other):
        if getattr(self._fifteen, "bounded", None):
            from ..flow_bounded import gross_limit

            run = self._fifteen
            left = gross_limit(run) - other.notional * 10000 / account.balance.equity
            cap = min(run.rule.targetBps, run.bounded.review.perSymbolBps, int(left))
            if symbol in book or len(book) >= run.seats or cap <= 0:
                raise EntryCheck("entry_target")
            return cap
        w = self._inventory_window()
        if not w:
            return self._fifteen.rule.targetBps
        from .. import demo_portfolio as portfolio

        equity = account.balance.equity
        prior = (
            portfolio.exposure(book[symbol], account.positions[symbol]).notional
            if symbol in book
            else Decimal(0)
        )
        limit = min(
            self._fifteen.orders.caps[symbol],
            int(w.gross_bps - other.notional * 10000 / equity),
            int(w.review.perSymbolBps - prior * 10000 / equity),
        )
        if limit <= 0:
            raise EntryCheck("entry_target")
        return limit

    def _check_entry(self, body: dict, *, deadline=None):
        """发出新增委托前复核当前合约和账户，不改动任何交易所设置。"""
        if self._unknown:
            raise DemoError("unknown", "存在未核实委托，暂停新增风险", unknown=True)
        approval, self._approved_entry = self._approved_entry, None
        if deadline is not None:
            if not approval or approval[0] != body or deadline != approval[4]:
                raise EntryCheck("entry_intent")
            self._identity()
            # 组合委托稍后必定重新读取完整账户（含余额），不重复请求余额。
            if len(approval) == 5:
                balance = funds(self.balance(), self._reader.server_ms())
                if balance.equity != approval[3].equity or balance.available != approval[3].available:
                    raise Rejected("预算复核时资金发生变化")
        else:
            self.verify()
        symbol = body["instId"]
        query = {"instType": "SWAP", "instId": symbol}
        at = self._reader.server_ms()
        raw_public = self._reader.get(Endpoint.PUBLIC, **query)
        raw_account = self._reader.get(Endpoint.PRODUCTS, **query)
        # 本次是单币只读核验。空列表、暂停合约、字段不合格及重复
        # 单币结果均不改变其他币种的账户或保护证据。
        try:
            public = catalog(raw_public, at)
            account = catalog(raw_account, at)
        except (Rejected, ArithmeticError) as exc:
            raise EntryCheck("entry_catalog") from exc
        result = intersection(public, account, set(banned_at(at) | quarantined(at)))
        product = result.products.get(symbol)
        if product is None:
            raise EntryCheck("entry_catalog")
        leverage = single(self._reader.get(Endpoint.LEVERAGE, instId=symbol, mgnMode="isolated"))
        if (
            leverage.get("instId") != symbol
            or leverage.get("posSide") != "net"
            or leverage.get("mgnMode") != "isolated"
            or not 1 <= number(leverage.get("lever"), positive=True) <= product.max_leverage
        ):
            raise EntryCheck("entry_leverage")
        size = Decimal(body["sz"])
        stop = Decimal(body["attachAlgoOrds"][0]["slTriggerPx"])
        if (
            size < product.minimum
            or size % product.lot
            or stop % product.tick
            or Decimal(body["px"]) % product.tick
        ):
            raise EntryCheck("entry_lot")
        if deadline is not None:
            if product != approval[1] or number(leverage["lever"], positive=True) != approval[2]:
                raise EntryCheck("entry_spec")
            # 最小张数与按比例开仓都重新核对两端上限。合约对象未包含这些可变限制。
            from ..demo_experiment_risk import FULL, max_size

            ceiling = max_size(
                single(raw_public), single(raw_account), disclosed_only=not self._target_percent
            )
            if ceiling is not None and size > ceiling:
                raise EntryCheck("entry_exchange")
            if len(approval) == 7:
                from .. import demo_portfolio as portfolio
                from ..demo_session_orders import Account

                # 临近提交重取全账户。原仓数量、身份、保护、可用和组合预算必须同时成立。
                held, extra = approval[5:]
                try:
                    fresh = Account.read(self, self._reader.server_ms, self._source)
                except (DemoError, AccountCheck):
                    raise
                except Rejected:
                    raise EntryCheck("held_snapshot") from None
                limit = (
                    self._fifteen.seats
                    if self._fifteen
                    else (self._strategy.positions if self._strategy else portfolio.MAX_COINS)
                )
                try:
                    other = portfolio.validate(
                        fresh,
                        held,
                        self._reader.server_ms(),
                        limit=limit,
                        strategy=self._fifteen or self._strategy,
                    )
                except portfolio.PortfolioCheck as exc:
                    code = "held_" + exc.code
                    raise EntryCheck(
                        code if code in entry_checks.CHECKS else "held_inventory"
                    ) from None
                except (DemoError, AccountCheck):
                    raise
                except Rejected:
                    raise EntryCheck("held_inventory") from None
                if (symbol in held or len(held) >= limit) and not self._increase(symbol, held):
                    raise EntryCheck("held_seat_cap")
                cash = self._target_percent == FULL
                if (
                    self._fifteen
                    and extra.notional * 10000
                    > fresh.balance.equity * self._entry_cap(symbol, fresh, held, other)
                ):
                    raise EntryCheck("entry_target")
                if self._increase(symbol, held):
                    own = portfolio.exposure(held[symbol], fresh.positions[symbol]) + extra
                    if not portfolio.fits(
                        portfolio.LIMITS, fresh.balance.equity, own, other + extra
                    ):
                        raise EntryCheck("entry_target")
                if not cash and self._target_percent:
                    target = fresh.balance.equity * self._target_percent / 100
                    if extra.notional * limit > target or other.notional + extra.notional > target:
                        raise EntryCheck("entry_target")
                try:
                    portfolio.budget(
                        fresh.balance,
                        other,
                        extra,
                        slots=limit if cash else self._risk_slots(),
                        cash=cash,
                        settled=portfolio.settled_margin(fresh, held) if cash else Decimal(0),
                    )
                except portfolio.PortfolioCheck as exc:
                    code = "entry_" + (exc.constraint or exc.code)
                    raise EntryCheck(
                        code if code in entry_checks.SKIP else "held_inventory"
                    ) from None
                return
            symbol = None  # Daily 仍只允许全账户空仓。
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

    @_operation
    def _receipt_pages(self, orders):
        """收尾只读首分页。限速、签名、错误归类和回执校验在会话线程执行。"""
        if not self._exits_only or not 1 <= len(orders) <= 5:
            raise Rejected("收尾复核范围异常")
        self._ready()
        queries = []
        for order in orders:
            symbol = check_symbol(order.symbol)
            queries.append(
                (Endpoint.ORDER, {"instId": symbol, "clOrdId": identifier(order.client_id)})
            )
            if order.exchange_id:
                queries.append(
                    (
                        Endpoint.FILLS,
                        {
                            "instId": symbol,
                            "instType": "SWAP",
                            "ordId": _exchange_id(order.exchange_id),
                            "limit": "100",
                        },
                    )
                )
        return self._read_heads(queries, workers=5)

    def _read_heads(self, queries, *, workers):
        """只并发固定 GET 的网络等待。申请限速名额、签名、解码和出错归类均在会话锁内串行。"""
        pages = {}
        jobs = {}
        reader = self._reader
        with ThreadPoolExecutor(
            max_workers=min(workers, len(queries)), thread_name_prefix="demo-check"
        ) as pool:
            for endpoint, query in queries:
                key = endpoint, frozenset(query.items())
                reader.trace = (endpoint.name, uuid4().hex, None)
                try:
                    reader.throttle(endpoint)
                except DemoError as exc:
                    pages[key] = reader.trace, exc
                    continue
                request = reader._read_request(endpoint, **query)
                jobs[key] = (
                    reader.trace,
                    pool.submit(self._client.send, request, auth=None, follow_redirects=False),
                )
            for key, (trace, task) in jobs.items():
                reader.trace = trace
                try:
                    rows = reader._decode(task.result())
                except (httpx.HTTPError, OSError) as exc:
                    rows = _transport_error(exc)
                except DemoError as exc:
                    if exc.kind not in (
                        "network",
                        "timeout",
                        "rate_limit",
                        "not_found",
                        "protocol",
                        "validation",
                    ):
                        raise
                    rows = exc
                except (ValueError, Rejected, KeyError, TypeError):
                    rows = DemoError(
                        "protocol",
                        {
                            Endpoint.PUBLIC: "无法解析模拟公开清单",
                            Endpoint.PRODUCTS: "无法解析专户清单",
                            Endpoint.ALGOS: "无法解析保护清单",
                        }.get(key[0], "无法解析原单回报"),
                    )
                pages[key] = reader.trace, rows
        return pages

    @contextmanager
    def receipt_reads(self, orders):
        # 首页仅在这一次核对中可消费一次。后续分页与双号补查沿用原接口。
        with self._lock:
            try:
                self._reader.receipt_pages = {}
                self._reader.receipt_pages = self._receipt_pages(orders)
                yield
            finally:
                self._reader.receipt_pages = None

    @_operation
    def finish_exits(self, exits):
        """仅同一已授权收尾波次。共用一次身份与实仓复核，只有 HTTP 传输并发。"""
        if not self._exits_only or not self._running or self._write_hold:
            raise DemoError("paused", "没有模拟收尾权限")
        exits = deepcopy(exits)
        if not 1 <= len(exits) <= 5:
            raise Rejected("收尾数量不符")
        symbols, keys = set(), set()
        for body, _ in exits:
            _validate_body(body)
            key = body["clOrdId"]
            if (
                not body["reduceOnly"]
                or body["instId"] in symbols
                or key in keys
                or key in self._submitted
                or key in self._ids
            ):
                raise Rejected("收尾只允许不同原仓的单次只减仓")
            symbols.add(body["instId"])
            keys.add(key)
        self._identity()
        rows = self.positions()
        nets = net_positions(rows)
        averages = {r["instId"]: r["avgPx"] for r in rows if r["instId"] in symbols}
        results = {}
        queued, dispatched = {}, {}
        with ThreadPoolExecutor(max_workers=len(exits), thread_name_prefix="demo-reduce") as pool:
            for body, average in exits:
                symbol, key = body["instId"], body["clOrdId"]
                net = nets.get(symbol)
                if (
                    not net
                    or (net > 0) != (body["side"] == "sell")
                    or abs(net) != Decimal(body["sz"])
                    or number(averages[symbol], positive=True) != average
                ):
                    results[key] = (None, DemoError("validation", "原仓方向、均价或数量已改变"))
                    continue
                try:
                    future = self._submit(body, cancel=False, pool=pool, dispatched=dispatched)
                    queued[key] = (symbol, future)
                except DemoError as exc:
                    results[key] = (None, exc)
                    # 一旦闸门失效，同波次未交给传输的其余意图一并作废。
                    for other in keys - queued.keys() - results.keys():
                        results[other] = (None, exc)
                    break
            for key, (symbol, future) in queued.items():
                # 等待本币线程结束后再读交接时间。只有传输前明确拒绝才可标记未发送。
                error = future.exception()
                if key not in dispatched and isinstance(error, DemoError):
                    results[key] = (None, error)
                    continue
                try:
                    result = self._write_result(symbol, key, False, future.result, grouped=True)
                except DemoError as exc:
                    result = exc
                results[key] = (dispatched.get(key), result)
        return results

    def _submit(self, body: dict, *, cancel: bool, deadline=None, pool=None, dispatched=None):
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

        def transmit():
            return self._client.send(request, auth=None, follow_redirects=False)

        if pool is not None:
            # 工作线程可能排队。只减仓权限也必须在交给 HTTP 前核对，不持锁等待网络。
            if cancel or not body["reduceOnly"] or dispatched is None:
                raise DemoError("validation", "并发通道只允许已核实的只减仓")
            with self._switch:
                generation = self._generation
                if (
                    not self._running
                    or not self._exits_only
                    or not self._verified
                    or self._write_hold
                ):
                    raise DemoError("paused", "没有模拟收尾权限")

            def dispatch_exit():
                _environment()
                with self._switch:
                    if (
                        self._generation != generation
                        or not self._running
                        or not self._exits_only
                        or not self._verified
                        or self._write_hold
                    ):
                        raise DemoError("paused", "收尾权限已变化，排队中的委托未发送")
                    dispatched[client_id] = self._reader.server_ms()
                    self._submitted[client_id] = body
                return transmit()

            return pool.submit(dispatch_exit)

        with self._switch:
            if self._exits_only and (cancel or not body["reduceOnly"]):
                raise DemoError("paused", "正在收尾，禁止新增或撤单")
            sent_at = self._reader.server_ms()
            if deadline is not None and sent_at >= deadline:
                raise EntryCheck("entry_expired")
            if not self._running or not self._verified or self._write_hold:
                raise DemoError("paused", "请先手动启动已验证的模拟会话")
            if cancel:
                self._cancels.add(client_id)
            else:
                self._submitted[client_id] = body

        if not cancel:
            # 本机交给 HTTP 传输层的时刻，不能证明对端已受理。
            self._last_dispatch = (client_id, sent_at)
        return self._write_result(symbol, client_id, cancel, transmit)

    def _write_result(self, symbol, client_id, cancel, transmit, *, grouped=False):
        try:
            self._reader.trace = ("CANCEL" if cancel else "PLACE", uuid4().hex, None)
            response = transmit()
            self._reader.trace = (*self._reader.trace[:2], response.status_code)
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
                self._reader.limited(
                    "/api/v5/trade/cancel-order" if cancel else "/api/v5/trade/order", response
                )
            # 发送后的本地样本过期不能证明交易所拒单，按未知结果保留原编号。
            definitive = {
                "50011",
                "50030",
                "50036",
                "50040",
                "50061",
                "50101",
                "50102",
                "50103",
                "50104",
                "50105",
                "50106",
                "50107",
                "50108",
                "50109",
                "50110",
                "50111",
                "50112",
                "50113",
                "50114",
                "50119",
                "50120",
                "50121",
                "50123",
            }
            if (exc.kind == "rejected" or exc.code in definitive) and exc.kind in {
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
        self._unresolved_ids.add(client_id)
        unknown = DemoError(
            error.kind, f"{error}，委托结果待核对，禁止重发", code=error.code, unknown=True
        )
        unknown.demo_trace = self._reader.trace
        if sample_retry(error):
            unknown.diagnostic = error.diagnostic
            unknown.clock_values = error.clock_values
        if error.kind != "redirect" and not grouped:
            unknown.evidence = self._collect(symbol, client_id)
            if not cancel and error.kind in ("timeout", "network") and unknown.evidence.order:
                self._owned.add(client_id)
        raise unknown from None

    @_operation
    def evaluation_mark(self):
        from ..demo_experiment import SYMBOL
        from ..demo_session_orders import QUOTE_MS

        self._ready()
        if not self._running or self._exits_only:
            raise Rejected("实验未在运行")
        row = single(self._reader.get(Endpoint.MARK, instType="SWAP", instId=SYMBOL))
        stamp = timestamp(row.get("ts"))
        at = self._response_clock(stamp)
        if row.get("instId") != SYMBOL or not 0 <= at - stamp < QUOTE_MS:
            raise Rejected("本轮标记价格或时钟未核实")
        return stamp, format(number(row.get("markPx"), positive=True), "f")

    @_operation
    def pair_quotes(self, names, required, deadline, report):
        from ..demo_pair import PairRun
        from ..flow_orders import quotes

        self._ready()
        if (
            (type(self._fifteen) is not PairRun and not self._fixture_run(self._fifteen))
            or not self._running
            or self._exits_only
            or self._write_hold
            or self._unknown
        ):
            raise Rejected("配对模拟场次或对账状态未核实")
        issues = dict.fromkeys(names, "")
        products, _, _, eligible = self._scan_catalog(issues)
        selected = {s: eligible[s] for s in sorted(names) if s in eligible}
        report["eligible"] = frozenset(selected)
        for s in names - selected.keys():
            if not issues[s]:
                issues[s] = {
                    "public_missing": "行情市场缺失",
                    "public_face": "面值不符",
                    "public_history": "上市时间不足",
                }.get(self.features.excluded.get(s), "行情规格不符")
        report["issues"] = {s: reason for s, reason in issues.items() if reason}
        result = quotes(self._reader, selected, required=required, deadline=deadline, report=report)
        self._scan_products = {q.symbol: products[q.symbol] for q in result}
        return result

    @_operation
    def fifteen_quotes(self):
        from ..demo_scan import quotes

        self._ready()
        if not self._fifteen or not self._running or self._exits_only:
            raise Rejected("模拟场次或预测时钟未核实")
        return quotes(self._reader, self._scan_products) if self._scan_products else {}

    @_operation
    def three_market(self):
        from ..demo_scan import quotes

        self._ready()
        products, universe, unsupported, eligible = self._scan_catalog()
        prices = quotes(self._reader, eligible) if eligible else {}
        self._scan_products = {s: products[s] for s in prices}
        return products, universe, unsupported, prices

    def _pair_catalog(self):
        # 仅本次筛选共用这两页。最终发单仍逐币重取，绝不复用上一轮的专户权限。
        queries = [(route, {"instType": "SWAP"}) for route in (Endpoint.PUBLIC, Endpoint.PRODUCTS)]
        pages = self._read_heads(queries, workers=2)
        result = []
        for route, query in queries:
            self._reader.trace, rows = pages[route, frozenset(query.items())]
            if isinstance(rows, DemoError):
                raise rows
            result.append(rows)
        return result

    def _scan_catalog(self, issues=None):
        from ..demo_scan import discover

        self._scan_products = {}
        if not self._running or self._exits_only:
            raise Rejected("未核实扫描时钟或会话")
        products, universe, unsupported = discover(
            self._reader,
            features=self.features,
            isolate=self._fifteen is not None,
            issues=issues,
            pages=self._pair_catalog() if issues is not None else None,
        )
        if self.features:
            self.features.match(products, self.account_clock(), isolate=self._fifteen is not None)
        eligible = {
            s: p for s, p in products.items() if not self.features or s in self.features.specs
        }
        return products, universe, unsupported, eligible

    def public_minutes(self):
        """仅在已对账空仓后使用。与会话完全分离，不携带身份、权限或私有连接。"""
        if self._source == "fixture" and self._mock_transport is None:
            raise Rejected("离线传输缺失")
        if self.features:
            from .features import Features

            market = Features(self._mock_transport, clock=self._reader.clock.snapshot())
            market.specs = self.features.specs.copy()
            market.after, market.until = self.features.after, self.features.until
            return market
        reader = _Reader(None, None)
        reader.clock = self._reader.clock.snapshot()
        reader._offset = self._reader._offset
        reader._synced_at = self._reader._synced_at
        reader._calls[Endpoint.CANDLES] = deepcopy(self._reader._calls[Endpoint.CANDLES])
        reader._until[Endpoint.CANDLES] = self._reader._until.get(Endpoint.CANDLES, 0)
        return _PublicMinutes(reader, self._mock_transport)

    @_operation
    def research_minutes(self, symbol, anchor):
        check_symbol(symbol)
        self._ready()
        if self.features:
            if self.account_clock() // 60000 * 60000 != anchor:
                raise bar_error("bar_anchor")
            return self.features.research_minutes(symbol, anchor)
        return _minutes(self._reader, symbol, anchor)

    @_operation
    def experiment_hours(self, target, *, shadow=False):
        from ..demo_experiment import SYMBOL
        from ..market import DAY, HOUR

        self._ready()
        at = self._reader.server_ms()
        if (
            not self._running
            or self._exits_only
            or target % HOUR
            or (target % DAY != 0) is not shadow
            or not target - HOUR <= at < target
        ):
            raise Rejected("不在前瞻实验发报窗口")
        rows = self._reader.get(
            Endpoint.CANDLES, instId=SYMBOL, bar="1H", after=str(target - HOUR), limit="25"
        )
        return rows, self.account_clock()

    @_operation
    def experiment_order(self, funds, side, target):
        from ..demo_experiment import ENTRY_MS
        from ..demo_experiment_risk import proposal
        from ..market import DAY

        self._ready()
        at = self._reader.server_ms()
        if (
            not self._running
            or self._exits_only
            or target % DAY
            or not target <= at < target + ENTRY_MS
        ):
            raise Rejected("不在模拟委托窗口")
        from ..demo_session_orders import QUOTE_MS

        self._approved_entry = None
        order, quote = proposal(self._reader, funds, side, target)
        self._approved_entry = (
            order_shape(order),
            order.signal.instrument,
            order.leverage,
            funds,
            min(quote + QUOTE_MS, target + ENTRY_MS),
        )
        return order, quote

    def discard_entry(self):
        """本地成本未通过时撤销尚未使用的单次报价许可，绝不发出请求。"""
        self._approved_entry = None

    @_operation
    def review_market(self, symbol, leg):
        """只取既有净仓的退出侧报价、深度与现行费率，不产生意图或取得交易权。"""
        from ..demo_experiment_risk import SIDES, _quote, _spec, _weighted_price

        self._ready()
        if not self._running or self._write_hold or self._exits_only or self._unknown:
            raise DemoError("paused", "未取得续持权限")
        held = leg["holding"]
        net = number(held["net"], signed=True)
        product, leverage, _, fee, caps = _spec(self._reader, check_symbol(symbol), True)
        if (
            (
                self.features
                and (symbol not in self.features.specs or self.features.specs[symbol][1] != product)
            )
            or product.contract_value != number(leg["face"], positive=True)
            or leverage != leg["leverage"]
            or abs(net) % product.lot
            or abs(net) > min(caps.values())
        ):
            raise Rejected("原仓规格或杠杆不符")
        ladder = []
        mark, edge, quote, depth, spread = _quote(
            self._reader, product, SIDES["sell" if net > 0 else "buy"], ladder=ladder
        )
        # 深度不足时调用方优先报告深度失败，不从可见部分外推全仓价格。
        vwap = _weighted_price(ladder, abs(net)) if depth >= abs(net) else edge
        slip = max(abs(mark - edge), abs(mark - vwap)) * 10000 / mark
        return mark, quote, depth, spread, fee * 10000, slip

    @_operation
    def short_horizon_order(self, account, forecast, book):

        from .. import demo_portfolio as portfolio
        from ..demo_scan import domain
        from ..demo_three import BAR, COST, IDENTITY, PUBLIC, PUBLIC_SOURCE, STEP
        from ..demo_three_strategy import CONTRACT, FULL, sizing_fields
        from ..demo_three_strategy import direction as classify

        self._ready()
        self._approved_entry = None
        symbol = check_symbol(forecast["instId"])
        if self._fifteen is not None:
            if (
                not self._running
                or self._exits_only
                or self._write_hold
                or self._unknown
                or (
                    (symbol in book or len(book) >= self._fifteen.seats)
                    and not self._increase(symbol, book)
                )
                or not self.features
                or symbol not in self._scan_products
                or symbol not in self.features.specs
                or self.features.specs[symbol][1] != self._scan_products[symbol]
            ):
                raise Rejected("15 分钟行情、专户或持仓状态未核实")
            at = self._reader.server_ms()
            from ..demo_experiment_risk import LeverageMismatch, PriceDrift

            self._entry_stage = "意图核验"
            direction = self._fifteen.preflight(forecast, at, book)
            try:
                priced = self._priced_entry(
                    account, forecast, book, symbol, direction, self._fifteen.seats, at
                )
            except LeverageMismatch as exc:
                self._approved_entry = None
                self._entry_stage = "逐仓杠杆"
                error = DemoError("validation", str(exc))
                error.actual_leverage = exc.actual
                raise error from None
            except PriceDrift as exc:
                self._approved_entry = None
                error = DemoError("validation", str(exc))
                error.price_drift = True
                raise error from None
            try:
                self._entry_stage = "意图消费"
                self._fifteen.consume(forecast, self._reader.server_ms(), book)
            except Exception:
                self._approved_entry = None
                raise
            return priced
        if forecast.get("featureSha256") != (PUBLIC if self.features else None):
            raise Rejected("行情来源与授权不符")
        if self.features and (
            symbol not in self.features.specs
            or forecast.get("dataSource")
            != ("fixture" if self._source == "fixture" else PUBLIC_SOURCE)
            or self.features.specs[symbol][1] != self._scan_products.get(symbol)
            or any(forecast.get(k) != v for k, v in self.features.metadata(symbol).items())
        ):
            raise Rejected("公开行情与模拟合约不符")
        t = forecast["targetStart"]
        p = number(forecast["probabilityUp"])
        r = number(forecast["expectedReturnBps"], signed=True)
        limit = portfolio.MAX_COINS
        if self._strategy:
            from ..demo_three_strategy import execution, frozen_fields

            contract = execution(self._strategy)
            if type(forecast.get("strategyLimit")) is not int or any(
                type(forecast.get(k)) is not type(v) or forecast.get(k) != v
                for k, v in frozen_fields(self._strategy).items()
            ):
                raise Rejected("策略身份与本场授权不符")
            direction = self._strategy.compare(p, r)[0]
            limit = self._strategy.positions
        else:
            contract = CONTRACT
            direction = classify(p, r)
        at = self._reader.server_ms()
        if (
            not self._running
            or self._exits_only
            or self._write_hold
            or forecast.get("experimentSha256") != contract
            or forecast.get("notionalPercent", 0)
            != sizing_fields(self._target_percent)["notionalPercent"]
            or forecast.get("fullBudget", False) is not (self._target_percent == FULL)
            or forecast.get("sizingSha256")
            != sizing_fields(self._target_percent).get("sizingSha256")
            or any(forecast.get(k) != v for k, v in IDENTITY.items())
            or forecast.get("modelExecutionEnabled") is not False
            or forecast.get("reused")
            or forecast.get("predictionKind") != "three_minute"
            or symbol not in self._scan_products
            or forecast.get("modelDomain") != domain(symbol)
            or not forecast["scanAt"] <= forecast["assessedAt"] <= forecast["receivedAt"]
            or not 0 <= at - forecast["scanAt"] < STEP
            or forecast["costBps"] != COST
            or p > 1
            or not direction in ("long", "short")
            or direction != forecast["side"]
            or t % BAR
            or forecast["targetEnd"] != t + STEP
            or not t <= forecast["receivedAt"] <= forecast["generatedAt"] <= at < t + BAR
            or not t <= at < t + BAR
        ):
            raise Rejected("三分钟实验信号、费用或时效不符")
        if symbol in book or len(book) >= limit or self._unknown:
            raise Rejected(portfolio.UNVERIFIED)
        return self._priced_entry(account, forecast, book, symbol, direction, limit, at)

    def _priced_entry(self, account, forecast, book, symbol, direction, limit, at):
        from copy import deepcopy

        from .. import demo_portfolio as portfolio
        from ..demo_experiment_risk import proposal
        from ..demo_pair import PairRun
        from ..demo_session_orders import QUOTE_MS
        from ..demo_three_strategy import FULL

        pair = type(self._fifteen) is PairRun
        t = forecast["targetStart"]
        self.sizing = {}
        funds = account.balance
        self._entry_stage = "持仓核验"
        other = portfolio.validate(
            account, book, at, limit=limit, strategy=self._fifteen or self._strategy
        )
        cash = self._target_percent == FULL
        settled = portfolio.settled_margin(account, book) if cash else Decimal(0)
        side = "buy" if direction == "long" else "sell"
        self._reader._research_top = None
        self._entry_stage = "合约与定价"
        order, quote = proposal(
            self._reader,
            funds,
            side,
            t,
            symbol=symbol,
            other=other,
            reference=number(forecast["referencePx"], positive=True),
            target_percent=self._target_percent,
            slots=limit,
            sizing=self.sizing,
            bounded=bool(pair and getattr(self._fifteen, "bounded", None)),
            allowed_levels=self._fifteen.bounded.levels if pair and getattr(self._fifteen,"bounded",None) else (1,),
            settled=settled,
            target_bps=self._entry_cap(symbol, account, book, other) if self._fifteen else None,
            **(
                {"entry_limits": self._fifteen.orders.entry_limits[symbol]}
                if pair and (self._inventory_window() or getattr(self._fifteen, "bounded", None))
                else {}
            ),
            **(
                {"exact_units": self._fifteen.orders.units(forecast)}
                if pair and self._fifteen.orders.exact
                else {}
            ),
        )
        self._entry_stage = "组合预算"
        portfolio.budget(
            funds,
            other,
            order.reservation,
            slots=limit if cash else self._risk_slots(),
            cash=cash,
            settled=settled,
        )
        if self._fixture_run(self._fifteen):
            self._fifteen.recheck(forecast, order, self.sizing)
        elif pair:
            self._entry_stage = "费用与容量"
            self._fifteen.orders.recheck(forecast, order, self.sizing)
        elif self._fifteen and self._fifteen.rule.coverCosts:
            fresh_cost = sum(
                number(self.sizing[k]) for k in ("entryFeeBps", "entrySpreadBps", "entrySlipBps")
            )
            signal = self._fifteen.round.decisions[symbol]
            if not self._fifteen.rule.recheck(signal.prediction, max(signal.cost, fresh_cost * 2)):
                raise Rejected(portfolio.NO_CAPACITY)
        self._entry_stage = "最新额度"
        if self._fifteen and order.reservation.notional * 10000 > funds.equity * self._entry_cap(
            symbol, account, book, other
        ):
            raise Rejected(portfolio.NO_CAPACITY)
        self._entry_stage = "合约复核"
        if order.signal.instrument != self._scan_products[symbol]:
            raise Rejected("扫描后合约规格已变化")
        self._entry_stage = "委托构造"
        self._approved_entry = (
            order_shape(order),
            order.signal.instrument,
            order.leverage,
            funds,
            min(quote + QUOTE_MS, t + 60_000),
            deepcopy(book),
            order.reservation,
        )
        recorder = getattr(self, "_research_record", None)
        if recorder is not None and self._reader._research_top is not None:
            recorder.enqueue("entry_top", symbol, order.client_id, *self._reader._research_top)
        return order, quote

    def _terminal_verified(self, client_id, order_id):
        # 仅在会话层已核对终态、完整逐笔及实仓后解除对应编号的未知状态。
        if self._ids.get(client_id) == order_id:
            self._unresolved_ids.discard(client_id)
            self._unknown = bool(self._unresolved_ids)

    def submitted_at(self, client_id):
        last = self._last_dispatch
        return last[1] if last and last[0] == client_id else None

    @_operation
    def place(self, body: dict, *, deadline=None) -> dict:
        self._last_dispatch = None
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
            self._check_entry(body, deadline=deadline)
        return self._submit(body, cancel=False, deadline=deadline)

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


class _PublicMinutes:
    def account_clock(self):
        return self.reader.server_ms()

    def __init__(self, reader, transport):
        self.reader = reader
        self.transport = transport

    def research_minutes(self, symbol, anchor):
        try:
            with httpx.Client(
                timeout=0.4, transport=self.transport, follow_redirects=False, trust_env=False
            ) as client:
                self.reader.client = client
                return _minutes(self.reader, symbol, anchor)
        except httpx.HTTPError as exc:
            raise _transport_error(exc) from None


def bar_error(code):
    exc = DemoError("validation", "分钟行情锚点校验未通过")
    exc.diagnostic = code
    return exc


def _minutes(reader, symbol, anchor):
    from ..demo_three import BAR, COUNT

    check_symbol(symbol)

    at = reader.server_ms()
    if anchor != at // BAR * BAR:
        raise bar_error("bar_anchor")
    rows = reader.get(
        Endpoint.CANDLES, instId=symbol, bar="1m", after=str(anchor), limit=str(COUNT)
    )
    received = reader.server_ms()
    if not anchor <= received < anchor + BAR:
        raise bar_error("bar_rollover")
    return rows, received
