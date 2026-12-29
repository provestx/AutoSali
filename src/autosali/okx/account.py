"""只读检查模拟专户。校验成功也不会产生执行权限。"""

import re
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
            "专户身份": "模拟账户 UID 匹配",
            "账户模式": "合约、净持仓",
            "USDT 权益与可用余额": "已核实",
            "只读预检时间": self.at_ms,
            "密钥含交易权限": self.trade_permission,
            "逐仓交集合约数": len(self.catalog.products),
            "存在持仓或挂单待核对": self.pending_review,
            "公告与历史覆盖": "须另行核实",
            "下单": "禁止",
        }


# 界面只接收本地固定类别。禁止用返回的字段值或异常正文拼出诊断。
ACCOUNT_CHECKS = {
    "algo_insttype": "保护单 instType 字段无效",
    "algo_instid": "保护单 instId 字段无效",
    "algo_algoid": "保护单 algoId 字段无效",
    "algo_algoclordid": "保护单 algoClOrdId 字段无效",
    "algo_tdmode": "保护单 tdMode 字段无效",
    "algo_posside": "保护单 posSide 字段无效",
    "algo_side": "保护单 side 字段无效",
    "algo_ordtype": "保护单 ordType 字段无效",
    "algo_reduceonly": "保护单 reduceOnly 字段无效",
    "algo_state": "保护单 state 字段无效",
    "algo_sltriggerpxtype": "保护单 slTriggerPxType 字段无效",
    "algo_sltriggerpx": "保护单 slTriggerPx 字段无效",
    "algo_slordpx": "保护单 slOrdPx 字段无效",
    "algo_sz": "保护单 sz 字段无效",
    "algo_closefraction": "保护单 closeFraction 字段无效",
    "algo_tptriggerpx": "保护单 tpTriggerPx 字段无效",
    "algo_ctime": "保护单 cTime 字段无效",
    "algo_utime": "保护单 uTime 字段无效",
    "algo_rows": "保护单列表结构异常",
    "algo_page": "保护单分页记录冲突",
    "algo_cursor": "保护单分页游标重复",
    "algo_conflict": "保护单跨类型结果不一致",
    "algo_expired": "原仓已到复评时刻或触及退出线，保持暂停",
    "history_stop_missing": "原保护单详情暂缺，等待只读复查",
    "history_stop_rows": "原保护单详情不唯一或格式异常",
    "history_canceled": "保护单已撤销，不能据此认定平仓",
    "history_failed": "保护单触发失败或部分失败，须核实退出成交",
    "history_pending": "保护单未完全触发，继续只读核对",
    "history_state": "保护单 state 未知",
    "history_failcode": "保护单 failCode 与已生效状态矛盾",
    "history_trigger": "保护单 triggerTime 无效或超出持仓时段",
    "history_price": "保护单 slTriggerPx 与原保护价不符",
    "history_size": "保护单 actualSz 与原仓数量不符",
    "history_children": "保护单 ordIdList 缺失、拆单或编号无效",
    "history_child_conflict": "保护单 ordId 与 ordIdList 冲突",
    "history_used": "平仓子单 ordId 已被其他委托使用",
    "history_order_missing": "平仓子单详情暂缺，等待只读复查",
    "history_order_rows": "平仓子单详情不唯一或格式异常",
    "history_parent": "平仓子单 algoId 无法反向核对原保护单",
    "history_client": "平仓子单 algoClOrdId 与原编号不符",
    "history_order_sz": "平仓子单 sz 与原仓不符",
    "history_filled": "平仓子单 accFillSz 与原仓不符",
    "history_updated": "平仓子单 uTime 与触发时间不符",
    "history_fills_missing": "平仓子单逐笔成交暂缺，等待只读复查",
    "history_fill_order": "成交 instId 或 ordId 与子单不符",
    "history_trade": "成交 tradeId 无效或重复",
    "history_fill_side": "成交 side 与平仓方向不符",
    "history_fill_client": "成交 clOrdId 与平仓子单不符",
    "history_fill_time": "成交 fillTime 超出触发与子单完成区间",
    "history_fill_size": "成交 fillSz 无效",
    "history_total": "逐笔成交数量之和与原仓不符",
    "history_net": "原持仓净数量无效",
    "history_stop_insttype": "历史保护单 instType 未核实",
    "history_stop_instid": "历史保护单 instId 未核实",
    "history_stop_tdmode": "历史保护单 tdMode 未核实",
    "history_stop_posside": "历史保护单 posSide 未核实",
    "history_stop_side": "历史保护单 side 未核实",
    "history_stop_reduceonly": "历史保护单 reduceOnly 未核实",
    "history_stop_ordtype": "历史保护单 ordType 未核实",
    "history_stop_algoclordid": "历史保护单 algoClOrdId 未核实",
    "history_stop_actualside": "历史保护单 actualSide 未核实",
    "history_stop_sltriggerpxtype": "历史保护单 slTriggerPxType 未核实",
    "history_stop_slordpx": "历史保护单 slOrdPx 未核实",
    "history_order_insttype": "平仓子单 instType 未核实",
    "history_order_instid": "平仓子单 instId 未核实",
    "history_order_tdmode": "平仓子单 tdMode 未核实",
    "history_order_posside": "平仓子单 posSide 未核实",
    "history_order_side": "平仓子单 side 未核实",
    "history_order_reduceonly": "平仓子单 reduceOnly 未核实",
    "history_order_ordtype": "平仓子单 ordType 未核实",
    "history_order_ordid": "平仓子单 ordId 未核实",
    "history_order_state": "平仓子单 state 未核实",
    "algo_evidence": "原仓回执或保护证据发生变化，保持暂停",
    "account_uid": "模拟账户 UID 未核实",
    "account_type": "模拟账户类型与身份关系不符",
    "account_mode": "未核实合约模式",
    "position_mode": "未核实单向持仓",
    "auto_loan": "未核实自动借币已关闭",
    "copy_role": "未核实普通用户角色",
    "asset_currency": "余额币种缺失或重复",
    "time_account_invalid": "账户 uTime 缺失或格式无效",
    "time_account_ahead": "账户 uTime 略超前，重新校时仍未确认",
    "time_account_future": "账户 uTime 超前超过一秒，请核对时钟",
    "time_usdt_invalid": "USDT uTime 缺失或格式无效",
    "time_usdt_ahead": "USDT uTime 略超前，重新校时仍未确认",
    "time_usdt_future": "USDT uTime 超前超过一秒，请核对时钟",
    "time_other_invalid": "其他币种 uTime 缺失或格式无效",
    "time_other_ahead": "其他币种 uTime 略超前，重新校时仍未确认",
    "time_other_future": "其他币种 uTime 超前超过一秒，请核对时钟",
    "recheck_auth": "原授权或策略无法核实，请手动复核",
    "recheck_book": "仓位、挂单或保护与原记录不一致，请核对专户",
    "recheck_risk": "组合风险超限，请核对保证金和仓位",
    "recheck_timeout": "只读复核超时，请检查网络后重新验证",
    "time_position_ahead": "持仓 uTime 略超前，重新校时仍未确认",
    "time_pending_ahead": "挂单或保护单时间略超前，重新校时仍未确认",
    "time_pending_future": "挂单或保护单时间超前超过一秒，请核对时钟",
    "time_position_future": "持仓 uTime 超前超过一秒，请核对时钟",
    "asset_time": "账户或币种时间无效",
    "asset_debt": "存在负债、利息或负余额",
    "asset_busy": "其他币种存在冻结、占用或持仓风险",
    "asset_unverified": "其他币种的余额或占用信息不足",
    "usdt_missing": "缺少 USDT 余额记录",
    "usdt_equity": "未核实正数 USDT 权益",
    "usdt_available": "未核实 USDT 可用余额",
}


class AccountCheck(Rejected):
    def __init__(self, diagnostic: str):
        super().__init__(ACCOUNT_CHECKS[diagnostic])
        self.diagnostic = diagnostic


def verify_config(row: dict, expected: str, *, read_only_key: bool = False) -> bool:
    main = row.get("mainUid")
    if not (isinstance(expected, str) and UID.fullmatch(expected) and row.get("uid") == expected):
        raise AccountCheck("account_uid")
    if not (
        isinstance(main, str)
        and UID.fullmatch(main)
        and row.get("type") == ("0" if main == expected else "1")
    ):
        raise AccountCheck("account_type")
    if row.get("acctLv") != "2":
        raise AccountCheck("account_mode")
    if row.get("posMode") != "net_mode":
        raise AccountCheck("position_mode")
    if row.get("autoLoan") is not False:
        raise AccountCheck("auto_loan")
    if row.get("roleType") != "0":
        raise AccountCheck("copy_role")
    perm = row.get("perm")
    if not isinstance(perm, str):
        raise Rejected("无法核实权限")
    permissions = set(perm.split(","))
    if permissions not in ({"read_only"}, {"read_only", "trade"}):
        raise Rejected("缺少读取权限或存在额外权限")
    if read_only_key and "trade" in permissions:
        raise Rejected("本机向导只接受模拟盘只读密钥，禁止交易或提现权限")
    return "trade" in permissions


def _balance_time(value: object, at_ms: int, scope: str) -> None:
    try:
        updated = timestamp(value)
        if at_ms >= 1_000_000_000_000 and 1_000_000_000 <= updated < 10_000_000_000:
            raise Rejected("账户时间必须是 UTC 毫秒")
    except Rejected:
        raise AccountCheck(f"time_{scope}_invalid") from None
    if updated > at_ms:
        kind = "ahead" if updated - at_ms <= 1000 else "future"
        raise AccountCheck(f"time_{scope}_{kind}")


def _amount(item: dict, field: str) -> Decimal | None:
    value = item.get(field)
    if value in ("", None):
        return None
    try:
        return number(value, signed=True)
    except Rejected:
        raise AccountCheck("asset_unverified") from None


def _idle(item: dict) -> None:
    # OKX 将权益、现金、可用余额和冻结金额分别列示。非 USDT 永不纳入预算。
    markers = {
        field: _amount(item, field)
        for field in ("frozenBal", "ordFrozen", "isoEq", "upl", "isoUpl", "stgyEq", "fixedBal")
    }
    if any(markers.values()):
        raise AccountCheck("asset_busy")
    equity, available, cash = (_amount(item, field) for field in ("eq", "availBal", "cashBal"))
    if any(value is not None and value < 0 for value in (equity, available, cash)):
        raise AccountCheck("asset_debt")
    # 余额可直接核对时兼容精简快照。否则只接受有独立冻结、挂单和逐仓核对依据的记录。
    if equity is not None and equity == available:
        return
    if (equity is None and cash is None) or not all(
        markers[k] == 0 for k in ("frozenBal", "ordFrozen", "isoEq")
    ):
        raise AccountCheck("asset_unverified")


def usdt_detail(row: dict, at_ms: int) -> dict:
    """仅使用 USDT 自身的时间和金额。闲置币种不会进入资金快照。"""
    currencies = {}
    account_at = row.get("uTime")
    if account_at not in (None, ""):
        _balance_time(account_at, at_ms, "account")
    for item in objects(row.get("details")):
        ccy = item.get("ccy")
        if (
            not isinstance(ccy, str)
            or not re.fullmatch("[A-Za-z0-9]{1,40}", ccy)
            or ccy.upper() in currencies
            or (ccy.upper() == "USDT" and ccy != "USDT")
        ):
            raise AccountCheck("asset_currency")
        # 闲置币种未列单币更新时间时，仅借账户时间检查快照，不回填或伪造单币时间。
        updated = item.get("uTime")
        if ccy != "USDT" and updated in (None, ""):
            updated = account_at
        _balance_time(updated, at_ms, "usdt" if ccy == "USDT" else "other")
        # 合约模式不适用的负债字段可能为空。有明确负债或利息时始终拒绝。
        if any(
            _amount(item, field)
            for field in ("liab", "isoLiab", "crossLiab", "uplLiab", "interest")
        ):
            raise AccountCheck("asset_debt")
        if ccy != "USDT":
            _idle(item)
        currencies[ccy.upper()] = item
    if "USDT" not in currencies:
        raise AccountCheck("usdt_missing")
    return currencies["USDT"]


def overview(row: dict) -> dict:
    """仅用于已核实余额的本地展示。估值缺失不代入 USDT 或阻断保护。"""

    def amount(item, key):
        try:
            return format(number(item.get(key), signed=True), "f")
        except Rejected:
            return None

    return {
        "totalEq": amount(row, "totalEq"),
        "notionalUsd": amount(row, "notionalUsd"),
        "currencies": [
            {
                "ccy": item["ccy"],
                **{key: amount(item, key) for key in ("cashBal", "eq", "availBal", "eqUsd")},
            }
            for item in sorted(row["details"], key=lambda i: (i["ccy"] != "USDT", i["ccy"]))
        ],
    }


def funds(row: dict, at_ms: int) -> Funds:
    item = usdt_detail(row, at_ms)
    try:
        equity = number(item.get("eq"), positive=True)
    except Rejected:
        raise AccountCheck("usdt_equity") from None
    try:
        available = number(item.get("availBal"))
    except Rejected:
        raise AccountCheck("usdt_available") from None
    return Funds(equity, available, timestamp(item.get("uTime")))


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
        raise Rejected("必须显式配置模拟账户")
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
