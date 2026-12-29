"""同一已授权模拟净仓的限时复评。无写入接口，预测标签不因续持而改变。"""

from decimal import Decimal
from uuid import uuid4

from . import demo_scan as market
from . import demo_three as three
from . import demo_three_strategy as strategy
from .okx.demo import DemoError
from .okx.wire import number
from .strategies.intent import weak_hold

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
    "risk_cap": "逐币或组合常规、兜底损失预算超限，仅减仓退出。",
    "gross_cap": "单币或组合名义预占超过对应限额的 100.5%，仅减仓退出。",
    "margin_cap": "组合保证金超过权益 25%，停止续持。",
    "available": "可用 USDT 未满足预留要求，停止续持。",
    "risk_data": "风险输入缺失或格式不符，停止续持。",
    "risk": "组合敞口、预留资金或原保护未通过，停止续持。",
    "market": "无法核实合约、费率或盘口，停止续持。",
    "cost": "单侧费率或退出价差超限，停止续持。",
    "depth": "退出方向五基点内可见深度不足以覆盖余仓，停止续持。",
    "stop": "触及原保护价，停止续持。",
    "strategy_stop": "标记价触及本场策略止损线，仅退出本币实际余仓。",
    "strategy_profit": "标记价触及本场策略止盈线，仅退出本币实际余仓。",
    "finish": "已收尾或未获续持授权，仅处理原仓退出。",
    "recovery": "原仓在故障期间已到复评时刻，按原保护规则退出。",
}


# 换仓只比较同一预测窗口的未来现金流。已付开仓手续费只进账本。
BUFFER = Decimal(2)
IMPACT = Decimal(1)
COST_FIELDS = (
    "edgeBps",
    "switchCostBps",
    "edgeAfterCostBps",
    "futureFeeBps",
    "spreadCostBps",
    "impactCostBps",
    "bufferBps",
)
WEAK = "短暂转弱，换向增益不足，保留原保护并缓冲一窗。"
KEEP = "同向信号仍合格，保持原仓和保护，不加仓。"
SKIP = "预测收益未覆盖双边手续费、价差、滑点和缓冲，不开仓。"


TRIAL = "探索信号，预期未覆盖费用。已登记模拟意图，请核对回执。"
WAIT_SYMBOL = "本场该币已核清退出，冷却六分钟后再等新预测，不直接反手。"
WAIT_SEAT = "本场刚退出的席位等待新窗口，不用旧信号换仓。"
WAIT_COST = "本场席位冷却中，换币预期未覆盖费用与缓冲，暂不补仓。"
REST = 2 * three.STEP


WAIT_FRESH = "本币刚核清退出，须等退出后的独立预测，不复用原窗口。"
WAIT_NET = "本币重入收益未覆盖双边费用、价差、滑点和缓冲，等待更强信号。"
WAIT_GAIN = "本币较退出时的改善不足，等待更强信号或下一独立窗口同向且仍覆盖成本。"
REENTER = "本币新信号较退出时的增益已覆盖成本，核对模拟回执。"
CONFIRMED = "本币退出后两次独立同向信号均覆盖当前预计成本，核对模拟回执。"
NO_BASE = "本币退出时无有效复评预测，新窗口已覆盖预计成本，核对模拟回执。"
REENTRY_FIELDS = ("exitProjectionBps", "reentryGainBps", "priorProjectionBps")
COST_SKIPS = (SKIP, WAIT_COST, WAIT_NET, WAIT_GAIN)


def settled_exit(state, symbol, book, at):
    """只记已核平的本币，保护退出也在这里落账。未成交、部分退出均不释放席位。"""
    leg = state.get("book", {}).get(symbol, {})
    if not leg.get("holding") or symbol in book:
        return {}
    record = {"at": at, **leg.get("exitSignal", {})}
    return {"settledExits": {**state.get("settledExits", {}), symbol: record}}


def reentry(exit_record, entry, prior, *, prefrozen=False):
    """平仓后按当前方向比较。旧预测只作信号变化的基准，不累加跨窗口收益。"""
    target = entry["targetStart"]
    if (
        target <= exit_record["at"]
        or entry.get("reused")
        or (entry["generatedAt"] < target and not prefrozen)
        or (
            prefrozen
            and not (exit_record["at"] < entry["inputEnd"] <= entry["generatedAt"] < target)
        )
        or entry["forecastKeySha256"] == exit_record.get("key")
        or target < exit_record.get("end", 0)
    ):
        return WAIT_FRESH
    sign = 1 if entry["side"] == "long" else -1
    edge = sign * number(entry["expectedReturnBps"], signed=True)
    cost = number(entry["switchCostBps"])
    baseline = exit_record.get("expected")
    if baseline is not None:
        projection = sign * number(baseline, signed=True)
        gain = edge - projection
        entry.update(exitProjectionBps=format(projection, "f"), reentryGainBps=format(gain, "f"))
    if edge <= cost:
        return WAIT_NET
    if baseline is None:
        return NO_BASE
    if gain > cost:
        return REENTER
    # 退出预测不无限约束后续窗口。仅接受紧邻且互不重叠的两次同向净正信号。
    if (
        prior
        and prior.get("side") == entry["side"]
        and prior["targetEnd"] == target
        and prior["targetStart"] > exit_record["at"]
        and prior["targetStart"] >= exit_record["end"]
        and (not prefrozen or prior["inputEnd"] > exit_record["at"])
        and prior["forecastKeySha256"] not in (entry["forecastKeySha256"], exit_record["key"])
    ):
        previous = sign * number(prior["expectedReturnBps"], signed=True)
        entry["priorProjectionBps"] = format(previous, "f")
        if previous > cost:
            return CONFIRMED
    return WAIT_GAIN


def turnover(state, symbol, book, capacity, at):
    """只在成交核实后随账本原子更新。未成交不消耗空席，原保护退出也计冷却。"""
    if state.get("reviewSha256") != strategy.TRIAL_REVIEW:
        return {}
    before = bool(state.get("book", {}).get(symbol, {}).get("holding"))
    after = bool(book.get(symbol, {}).get("holding"))
    if before == after:
        return {}
    # 保留上一分钟仍可能在评估的窗口，不能因同轮其他币核清而提前解禁。
    cutoff = at // three.BAR * three.BAR
    seats = [t for t in state.get("closedSeats", []) if t + REST > cutoff]
    symbols = {k: v for k, v in state.get("restUntil", {}).items() if v > cutoff}
    if before:
        seats.append(at)
        symbols[symbol] = at + REST
    free = capacity - sum(bool(item.get("holding")) for item in book.values())
    # 已核实的新成交优先用闲席，其次用最早退出的席位。未知单独由组合全额预占。
    return {"closedSeats": sorted(seats)[-free:] if free > 0 else [], "restUntil": symbols}


def trial_gate(state, capacity, symbol, target, covered):
    # 按预测起点检查，排队信号不能靠等待变成新信号。原仓的费用已发生，不重复收费。
    if target < state.get("restUntil", {}).get(symbol, 0):
        return WAIT_SYMBOL
    seats = sorted(t for t in state.get("closedSeats", []) if t + REST > target)
    # 尚未确认的开仓也预占席位，不能让两笔意图共用同一退出窗口。
    reserved = len(state.get("book", {})) + len(seats) - capacity
    if reserved >= 0:
        if reserved >= len(seats) or seats[reserved] >= target:
            return WAIT_SEAT
        if not covered:
            return WAIT_COST
    return None


def compare(gain, fees, spreads, impact):
    cost = fees + spreads + impact + BUFFER
    return {
        k: format(v, ".10f")
        for k, v in zip(
            COST_FIELDS, (gain, cost, gain - cost, fees, spreads, impact, BUFFER), strict=True
        )
    }


def entry_cost(expected, fee, spread, slip):
    # 预估新仓整个回合，滑点按相对标记价的单侧偏离超出半价差的部分计。
    impact = max(IMPACT, slip - spread / 2)
    return compare(abs(expected), 2 * fee, spread, 2 * impact)


def retain(same, direction, probability, expected, fee, spread, slip, weak):
    # 比较平旧 + 开反向两笔新交易；后续同等退出成本相抵。
    signed = expected if same == "long" else -expected
    support = probability if same == "long" else 1 - probability
    facts = compare(-2 * signed, 2 * fee, spread, 2 * max(IMPACT, slip - spread / 2))
    if direction == same:
        return "renew", {**facts, "weakWindows": 0}
    if support <= Decimal(".48") and signed < 0:
        return "reverse", facts
    if weak_hold(support, signed, weak, Decimal(facts["edgeAfterCostBps"])):
        return "renew", {**facts, "weakWindows": weak + 1}
    return ("flat" if direction == "flat" else "reverse"), facts


def explain(code, facts):
    if code == "renew" and "weakWindows" in facts:
        return WEAK if facts["weakWindows"] else KEEP
    if code in ("flat", "reverse") and "edgeBps" in facts:
        return "反向风险、偏离或连续转弱超出缓冲，只减仓退出，不直接反手。"
    return REASONS[code]


def decision(api, model, leg, plan, prior, due, fixture, on_fault, *, cost_aware=False):
    held = leg["holding"]
    symbol, end = held["instId"], held["exitAt"]
    at = api.account_clock()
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
    signal = strategy.exit_signal(plan, net, number(held["average"], positive=True), mark)
    if signal:
        return signal, facts, []
    if (
        not end <= api.account_clock() < end + GRACE
        or not 0 <= api.account_clock() - quote < market.QUOTE_MS
    ):
        return "stale", facts, []
    row, events = three.assess(
        api,
        model,
        symbol,
        api.account_clock(),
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
        or not end <= api.account_clock() < end + GRACE
        or not 0 <= api.account_clock() - quote < market.QUOTE_MS
    ):
        result = "stale"
    elif not cost_aware and direction == "flat":
        result = "flat"
    elif not cost_aware and direction != ("long" if net > 0 else "short"):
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
    elif cost_aware:
        result, detail = retain(
            "long" if net > 0 else "short",
            direction,
            prob,
            expected,
            fee,
            spread,
            slip,
            leg.get("weakWindows", 0),
        )
        facts.update(detail)
        if result == "renew":
            row["positionDecision"] = "hold"
    else:
        result = "renew"
    row["reason"] = explain(result, facts)
    return result, facts, events


def compare_seat(row, book):
    """仅作等名义比较。无任何换币委托权，不能凭排名挤走仍受保护的仓位。"""
    eligible = []
    for key, leg in book.items():
        if (
            not leg.get("holding")
            or leg.get("pending")
            or leg.get("issue")
            or leg.get("holdStart") != row["targetStart"]
        ):
            continue
        raw = Decimal(leg["holdEdge"])
        current = raw if Decimal(leg["holding"]["net"]) > 0 else -raw
        eligible.append((current, key))
    if not eligible:
        return
    incumbent, key = min(eligible)
    held = book[key]
    # 入围阶段尚未取新标的专户费率，按容许的单边上限估算，不据此执行。
    spread = Decimal(held["holdSpread"])
    costs = compare(
        abs(Decimal(row["expectedReturnBps"])) - incumbent,
        Decimal(held["holdFee"]) + 5,
        (spread + Decimal(row["spreadBps"])) / 2,
        max(IMPACT, Decimal(held["holdSlip"]) - spread / 2) + IMPACT,
    )
    row.update(costs, comparedSymbol=key)
    row["reason"] = (
        "席位已满，换币增益不足，保留原仓。"
        if Decimal(costs["edgeAfterCostBps"]) <= 0
        else "席位已满，换币仅作比较，等待原仓独立退出并核清。"
    )
