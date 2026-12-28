"""同一已授权 3M 净仓的限时复评。无写入接口，预测标签不因续持而改变。"""

from decimal import Decimal
from uuid import uuid4

from . import demo_scan as market
from . import demo_three as three
from . import demo_three_strategy as strategy
from .okx.demo import DemoError
from .okx.wire import number

MAX_EXTENSIONS = 9
GRACE = 30_000
REASONS = {
    "renew": "新预测同向，原仓和保护不变，不加仓。",
    "reverse": "新预测反向，先只减仓退出。核对终态后等待新信号。",
    "flat": "新预测未达到原策略条件，只减仓退出。",
    "input": "未取得完整的新窗口，停止续持。",
    "stale": "复评时限已过或行情时间不符，停止续持。",
    "limit": "已达十个预测窗口上限，停止续持。",
    "manual": "其他风险仍须人工复核，停止续持。",
    "unknown_order": "提交结果未知，无法核实最坏敞口，停止续持。",
    "pending_order": "原委托未决，无法独立核实持仓与保护，停止续持。",
    "position_set": "实际持仓合约与账本不一致，停止续持。",
    "open_orders": "普通挂单尚未核清，停止续持。",
    "protection_count": "有效保护单数量与持仓数量不符，停止续持。",
    "seat_cap": "组合席位上限或配置不符，停止续持。",
    "leg_issue": "持仓归属或退出状态未核实，停止续持。",
    "position_size": "逐币净仓数量不符，停止续持。",
    "entry_price": "持仓均价与账本不一致，停止续持。",
    "protection": "原保护方向、数量或触发价不符，停止续持。",
    "risk_cap": "逐币或组合止损风险、名义预算超限，停止续持。",
    "gross_cap": "组合名义仓位超过权益 25%，停止续持。",
    "margin_cap": "组合保证金超过权益 25%，停止续持。",
    "available": "可用 USDT 未满足预留要求，停止续持。",
    "risk_data": "风险输入缺失或格式不符，停止续持。",
    "risk": "组合敞口、预留资金或原保护未通过，停止续持。",
    "market": "无法核实合约、费率或盘口，停止续持。",
    "cost": "单侧费率或退出价差超限，停止续持。",
    "depth": "退出方向五基点内可见深度不足以覆盖余仓，停止续持。",
    "stop": "触及原保护价，停止续持。",
    "finish": "已收尾或未获续持授权，仅处理原仓退出。",
    "recovery": "原仓在故障期间已到复评时刻，按原保护规则退出。",
}


def decision(api, model, leg, plan, prior, due, fixture, on_fault):
    held = leg["holding"]
    symbol, end = held["instId"], held["exitAt"]
    at = three.now_ms()
    if not end <= at < end + GRACE:
        return "stale", {}, []
    if leg.get("extensions", 0) >= MAX_EXTENSIONS:
        return "limit", {}, []
    if model is None or not prior or prior["targetEnd"] != end:
        return "input", {}, []
    try:
        mark, quote, depth, spread, fee, slip = api.review_market(symbol, leg)
    except DemoError as exc:
        if exc.kind not in ("protocol", "validation", "paused", "timeout", "network", "rate_limit"):
            raise
        if exc.kind != "paused" and str(exc) not in market.SAFE_REASONS:
            exc.market_symbol = symbol
            on_fault(exc, "market")
        return "market", {}, []
    facts = {
        "holdFeeBps": format(fee, "f"),
        "holdSlippageBps": format(slip, ".10f"),
        "holdSpreadBps": format(spread, ".10f"),
        "holdQuoteAt": quote,
    }
    net = number(held["net"], signed=True)
    if net * (mark - number(held["normal"], positive=True)) <= 0:
        return "stop", facts, []
    if (
        not end <= three.now_ms() < end + GRACE
        or not 0 <= api.account_clock() - quote < market.QUOTE_MS
    ):
        return "stale", facts, []
    row, events = three.assess(
        api,
        model,
        symbol,
        three.now_ms(),
        prior,
        fixture,
        due=due,
        extrapolate=True,
        on_fault=on_fault,
    )
    if not events:
        return "input", facts, []
    row.update(scanAt=at, modelDomain=market.domain(symbol), experimentSha256=strategy.CONTRACT)
    if "probabilityUp" not in row:
        return "input", facts, events
    prob = number(row["probabilityUp"])
    expected = number(row["expectedReturnBps"], signed=True)
    direction = plan.compare(prob, expected)[0] if plan else strategy.direction(prob, expected)
    row.update(
        decisionId=uuid4().hex,
        side=direction,
        comparisonSide=strategy.direction(prob, expected, comparison=True),
        quoteAt=quote,
        spreadBps=format(spread, ".10f"),
        **market.shadows(expected, spread),
    )
    facts["reviewId"] = row["decisionId"]
    if (
        row["targetStart"] != end
        or not end <= three.now_ms() < end + GRACE
        or not 0 <= api.account_clock() - quote < market.QUOTE_MS
    ):
        result = "stale"
    elif direction == "flat":
        result = "flat"
    elif direction != ("long" if net > 0 else "short"):
        result = "reverse"
    elif depth < abs(net):
        result = "depth"
    elif (
        fee > 5
        or spread > 10
        or slip > 10
        or abs(mark - number(row["referencePx"], positive=True))
        > Decimal(".002") * number(row["referencePx"], positive=True)
    ):
        result = "cost"
    else:
        result = "renew"
    row["reason"] = REASONS[result]
    return result, facts, events
