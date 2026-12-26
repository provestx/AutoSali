"""只读检查模拟专户。校验成功也不会产生执行权限。"""

from dataclasses import dataclass, field
from decimal import Decimal
from itertools import batched

from .notices import banned_at
from .products import Catalog, catalog, intersection
from .reviews import quarantined
from .wire import UID, Endpoint, Reader, Rejected, number, objects, single, timestamp

ALGO_TYPES = (
    "conditional,oco",
    "trigger",
    "move_order_stop",
    "chase",
    "iceberg",
    "twap",
    "smart_iceberg",
)


@dataclass(frozen=True, slots=True, repr=False)
class Funds:
    equity: Decimal
    available: Decimal
    updated_ms: int


@dataclass(frozen=True, slots=True)
class Preflight:
    at_ms: int
    trade_permission: bool
    funds: Funds = field(repr=False)
    catalog: Catalog = field(repr=False)
    isolated_leverage: dict[str, Decimal] = field(repr=False)
    pending_review: bool

    def summary(self) -> dict:
        return {
            "环境": "全球站模拟",
            "专户身份": "标准子账户匹配",
            "账户模式": "合约、净持仓",
            "USDT 权益与可用余额": "已核实",
            "只读预检时间": self.at_ms,
            "密钥含交易权限": self.trade_permission,
            "逐仓交集合约数": len(self.catalog.products),
            "存在持仓或挂单待核对": self.pending_review,
            "公告与历史覆盖": "须另行核实",
            "下单": "禁止",
        }


def verify_config(row: dict, expected: str, *, read_only_key: bool = False) -> bool:
    main = row.get("mainUid")
    if not (
        UID.fullmatch(expected)
        and row.get("uid") == expected
        and isinstance(main, str)
        and UID.fullmatch(main)
        and main != expected
        and row.get("type") == "1"
    ):
        raise Rejected("不是指定的独立标准子账户")
    if row.get("acctLv") != "2" or row.get("posMode") != "net_mode":
        raise Rejected("当前仅验证合约模式与净持仓，禁止自动切换")
    if row.get("autoLoan") is not False or row.get("roleType") != "0":
        raise Rejected("自动借币或跟单状态异常")
    perm = row.get("perm")
    if not isinstance(perm, str):
        raise Rejected("无法核实权限")
    permissions = set(perm.split(","))
    if permissions not in ({"read_only"}, {"read_only", "trade"}):
        raise Rejected("缺少读取权限或存在额外权限")
    if read_only_key and "trade" in permissions:
        raise Rejected("本机向导只接受模拟盘只读密钥，禁止交易或提现权限")
    return "trade" in permissions


def funds(row: dict, at_ms: int) -> Funds:
    details = objects(row.get("details"))
    if len(details) != 1 or details[0].get("ccy") != "USDT":
        raise Rejected("专户须仅持有 USDT")
    item = details[0]
    equity = number(item.get("eq"), positive=True)
    available = number(item.get("availBal"))
    updated = timestamp(item.get("uTime"))
    if updated > at_ms or any(
        number(item.get(k) or "0") != 0 for k in ("liab", "isoLiab", "crossLiab")
    ):
        raise Rejected("账户快照来自未来或存在负债")
    return Funds(equity, available, updated)


def pending(reader: Reader) -> bool:
    positions = objects(reader.get(Endpoint.POSITIONS))
    found = False
    for row in positions:
        if number(row.get("pos"), signed=True) != 0:
            if (row.get("instType"), row.get("mgnMode"), row.get("posSide")) != (
                "SWAP",
                "isolated",
                "net",
            ):
                raise Rejected("实际持仓模式与逐仓净持仓不符")
            found = True
    if found or objects(reader.get(Endpoint.ORDERS, limit="1")):
        return True
    return any(objects(reader.get(Endpoint.ALGOS, ordType=kind, limit="1")) for kind in ALGO_TYPES)


def preflight(reader: Reader, *, banned: frozenset[str] = frozenset()) -> Preflight:
    if not reader.keys:
        raise Rejected("必须显式配置模拟子账户")
    at = reader.sync()
    can_trade = verify_config(
        single(reader.get(Endpoint.CONFIG)), reader.keys.uid, read_only_key=reader.read_only_key
    )
    public = catalog(reader.get(Endpoint.PUBLIC, instType="SWAP"), at)
    account = catalog(reader.get(Endpoint.PRODUCTS, instType="SWAP"), at)
    result = intersection(public, account, set(banned | banned_at(at) | quarantined(at)))
    verified = {}
    for batch in batched(sorted(result.products), 20):
        rows = objects(reader.get(Endpoint.LEVERAGE, instId=",".join(batch), mgnMode="isolated"))
        seen = set()
        for row in rows:
            symbol = row.get("instId")
            if symbol not in batch or symbol in seen:
                raise Rejected("逐仓杠杆响应错配")
            seen.add(symbol)
            lever = number(row.get("lever"), positive=True)
            if (
                row.get("mgnMode") == "isolated"
                and row.get("posSide") == "net"
                and 1 <= lever <= result.products[symbol].max_leverage
            ):
                verified[symbol] = lever
        for symbol in batch:
            if symbol not in verified:
                result.exclude(symbol, "未能核实逐仓净持仓及杠杆")
    if not verified:
        raise Rejected("无逐仓可核实合约")
    review = pending(reader)
    balance = single(reader.get(Endpoint.BALANCE))
    end = reader.server_ms()
    return Preflight(end, can_trade, funds(balance, end), result, verified, review)
