"""三分钟模拟组合。不同合约分别核实净仓及保护，预算按绝对风险相加。"""

from decimal import Decimal

from .demo_experiment_risk import LIMITS
from .demo_session_orders import Account, amount
from .demo_three_strategy import CONTRACT, exit_signal
from .okx.wire import Rejected, check_symbol, number
from .risk.portfolio import DEMO_ENTRY_FEE, DEMO_EXIT_COST, Exposure, fits
from .risk.sizing import SINGLE_BACKUP, SINGLE_NORMAL, TOTAL_BACKUP, TOTAL_NORMAL

D = Decimal
MAX_COINS = 3  # 未选签名策略时保持原上限
MAX_SIGNED = 5
GROSS = D(".25")  # 沿用原单仓名义上限作为组合硬上限，禁止用多空互抵。
# 名义额度的相对比例。开仓留 20 bp 波动余量；持有时只对名义额使用 50 bp 分级线。
ENTRY_FACTOR = D(".998")
DRIFT_FACTOR = D("1.005")
SEATS_FULL = "本场席位已满，核清空席后再评估。"
NO_CAPACITY = "已达组合上限或风险预算不足。"
UNVERIFIED = "持仓、保护或在途回执尚未核实，禁止新增。"


def scoped(account, symbol):
    check_symbol(symbol)
    return Account(
        account.balance,
        {symbol: account.positions[symbol]} if symbol in account.positions else {},
        [r for r in account.orders if r["instId"] == symbol],
        [r for r in account.stops if r["instId"] == symbol],
    )


def pending_risk(account, leg, now):
    """只判断未决单对应净仓是否安全，不授予归属或执行权限。"""
    p = leg["pending"]
    body = p["body"]
    symbol = body["instId"]
    pos = account.positions.get(symbol)
    if pos is None:
        return None
    held = leg.get("holding")
    if held and p.get("increase"):
        from .demo_session_orders import increased

        base = number(held["net"], signed=True)
        if body["reduceOnly"] or not 0 <= (pos.net - base) * (1 if base > 0 else -1) <= number(
            body["sz"], positive=True
        ):
            return "未决增持与实仓不符，请核对。"
        expected = increased(held, p, pos.net) if pos.net != base else held
    elif held:
        base = number(held["net"], signed=True)
        if not body["reduceOnly"] or pos.net * base <= 0 or abs(pos.net) > abs(base):
            return "未决减仓与实仓不符，请立即人工核对。"
        expected = dict(held, net=amount(pos.net))
    else:
        if (
            body["reduceOnly"]
            or (pos.net > 0) != (body["side"] == "buy")
            or abs(pos.net) > number(body["sz"], positive=True)
        ):
            return "未决开仓与实仓不符，请立即人工核对。"
        expected = {
            "instId": symbol,
            "net": amount(pos.net),
            "clOrdId": body["clOrdId"],
            "normal": p["normal"],
            "backup": body["attachAlgoOrds"][0]["slTriggerPx"],
        }
    if not account.covered(expected, now):
        return "已有净仓，保护尚未核实。正在查原号，请立即核对模拟盘，不重发。"
    if (
        pos.net * (pos.mark - number(expected["normal"], positive=True)) <= 0
        or now >= (held or p)["exitAt"]
    ):
        return "在途净仓已到退出条件，优先核实原号，请立即核对模拟盘。"
    return None


def change(state, symbol, updates):
    """一次检查点原子更新一个币和全局未决标记，旧更新器也能识别未结案状态。"""
    book = state.get("book", {}).copy()
    symbol = check_symbol(symbol)
    leg = {**book.get(symbol, {}), **updates}
    if leg.get("pending") or leg.get("holding"):
        pending = leg.get("pending")
        if pending and pending["body"]["instId"] != symbol:
            raise Rejected(UNVERIFIED)
        if leg.get("holding") and leg["holding"]["instId"] != symbol:
            raise Rejected(UNVERIFIED)
        book[symbol] = leg
    else:
        book.pop(symbol, None)
    limit = MAX_COINS
    record = state.get("strategyRecord")
    if record:
        from .strategies.contract import FrozenStrategy
        from .strategies.portfolio import checked_entry

        identity = record["strategy"]
        plan = FrozenStrategy(checked_entry(record["entry"]), identity.get("strategyLimit", 1))
        if plan.identity != identity:
            raise Rejected(UNVERIFIED)
        limit = plan.positions
    if state.get("intentRecord"):
        from .demo_fifteen import restore_policy

        if record:
            raise Rejected(UNVERIFIED)
        restore_policy(state["intentRecord"], state["fifteen"])
        limit = state["intentRecord"]["limit"]
    if len(book) > limit:
        raise Rejected(NO_CAPACITY)
    return {
        "book": book,
        "bookContract": CONTRACT,
        "pending": any(v.get("pending") for v in book.values()) or None,
        "holding": any(v.get("holding") for v in book.values()) or None,
    }


def exposure(leg, pos=None):
    # 未决和部分成交按原委托全额预留。只减仓在途仍按退出前预算。
    r = leg["reserve"]
    risk = Exposure(
        *(number(r[k], positive=True) for k in ("normal", "backup", "notional", "margin"))
    )
    if not pos:
        return risk
    value = number(leg["face"], positive=True) * abs(pos.net)
    current = value * max(pos.mark, pos.average)
    # 保护距离随标记价格变化。预算只上调，浮盈不能抵扣其他持仓的风险。
    extra = max(D(0), (pos.mark - pos.average) * pos.net * number(leg["face"], positive=True))
    return Exposure(
        risk.normal + extra,
        risk.backup + extra,
        max(current, risk.notional),
        max(risk.margin, pos.margin or D(0)),
    )


def reserve_view(account, book, proofs, now):
    """仅供风险校验的当轮视图。不写入持仓、成交或检查点。"""
    result = book.copy()
    for symbol, leg in book.items():
        pending = leg.get("pending")
        if not pending:
            continue
        body = pending["body"]
        key = body["clOrdId"]
        pos = account.positions.get(symbol)
        qty = proofs.get(key)
        if (
            not qty
            or not pos
            or body["reduceOnly"]
            or leg.get("holding")
            or pending["state"] != "accepted"
            or not pending.get("ordId")
            or pending.get("cancelRequested")
            or leg.get("exitBlocked")
            or leg.get("issue")
            or qty > number(body["sz"], positive=True)
            or pos.net != (qty if body["side"] == "buy" else -qty)
            or (pos.average - number(body["px"], positive=True)) * pos.net > 0
            or pos.net * (pos.mark - number(pending["normal"], positive=True)) <= 0
            or now >= pending["exitAt"]
        ):
            continue
        # 这里保留完整 reserve，绝不按部分成交缩减。validate 会在提交前再核对同一实仓和原保护。
        held = {
            "instId": symbol,
            "clOrdId": key,
            "net": amount(pos.net),
            "average": amount(pos.average),
            "normal": pending["normal"],
            "exitAt": pending["exitAt"],
            "backup": body["attachAlgoOrds"][0]["slTriggerPx"],
        }
        if scoped(account, symbol).covered(held, now):
            result[symbol] = dict(leg, pending=None, holding=held, provisional=True)
    return result


class PortfolioCheck(Rejected):
    def __init__(self, code, message=UNVERIFIED, *, constraint=None):
        super().__init__(message)
        self.code = code
        self.constraint = constraint


def _inventory(account, book, now, *, limit, reconciling):
    """只核实专户、原仓和保护。额度是否充足由具体操作另行判断。"""
    if any(leg.get("pending") for leg in book.values()):
        raise PortfolioCheck("pending_order")
    if set(account.positions) != set(book):
        raise PortfolioCheck("position_set")
    if account.orders:
        raise PortfolioCheck("open_orders")
    if len(account.stops) != sum(
        len((leg.get("holding") or {}).get("parts", [None])) for leg in book.values()
    ):
        raise PortfolioCheck("protection_count")
    if type(limit) is not int or not 1 <= limit <= MAX_SIGNED or len(book) > limit:
        raise PortfolioCheck("seat_cap")
    positions = {}
    for symbol, leg in book.items():
        held = leg.get("holding")
        if not held or leg.get("issue") or leg.get("exitBlocked") or held["instId"] != symbol:
            raise PortfolioCheck("leg_issue")
        pos = account.positions[symbol]
        if pos.net != number(held["net"], signed=True):
            raise PortfolioCheck("position_size")
        if pos.average != number(held["average"], positive=True):
            raise PortfolioCheck("entry_price")
        if not reconciling and (
            pos.net * (pos.mark - number(held["normal"], positive=True)) <= 0
            or now >= held["exitAt"]
        ):
            raise PortfolioCheck("stop" if now < held["exitAt"] else "stale")
        if not scoped(account, symbol).covered(held, now):
            raise PortfolioCheck("protection")
        positions[symbol] = exposure(leg, pos)
    return positions


def local_exits(account, before, live, now, *, limit, session_id, strategy):
    """仅供续持。完整原仓计风险，禁止将本轮受理的减仓当作已释放资金。"""
    if (
        type(limit) is not int
        or not 0 < len(before) <= limit <= MAX_SIGNED
        or before.keys() != live.keys()
        or set(account.positions) != set(before)
        or account.orders
        or any(stop["instId"] not in before for stop in account.stops)
    ):
        raise PortfolioCheck("position_set")
    closing = set()
    total = Exposure()
    equity = account.balance.equity
    for s, leg in before.items():
        h = leg["holding"]
        pos = account.positions[s]
        if (
            leg.get("pending")
            or leg.get("issue")
            or leg.get("exitBlocked")
            or h["instId"] != s
            or pos.net != number(h["net"], signed=True)
            or pos.average != number(h["average"], positive=True)
        ):
            raise PortfolioCheck("leg_issue")
        risk = exposure(leg, pos)
        total += risk
        scope = scoped(account, s)
        if len(scope.stops) > 1 or any(
            stop.get("algoClOrdId") != h["clOrdId"] for stop in scope.stops
        ):
            raise PortfolioCheck("protection_count")
        missing = not scope.covered(h, now)
        stopped = pos.net * (pos.mark - number(h["normal"], positive=True)) <= 0
        over = risk.normal > equity * SINGLE_NORMAL or risk.backup > equity * SINGLE_BACKUP
        if not (
            missing or stopped or over or exit_signal(strategy, pos.net, pos.average, pos.mark)
        ):
            if live[s] != leg:
                raise PortfolioCheck("leg_issue")
            continue
        pending = live[s].get("pending") or {}
        body = pending.get("body", {})
        if not (
            live[s].get("holding") == h
            and live[s].get("reserve") == leg["reserve"]
            and not live[s].get("issue")
            and live[s].get("exitBlocked")
            and pending.get("sessionId") == session_id
            and pending.get("threeExit") is True
            and pending.get("exitAt") == h["exitAt"]
            and pending.get("state") == "accepted"
            and pending.get("ordId")
            and not pending.get("cancelRequested")
            and pending.get("decisionId") == h["decisionId"]
            and body.get("reduceOnly") is True
            and body.get("instId") == s
            and body.get("side") == ("sell" if pos.net > 0 else "buy")
            and number(body.get("sz"), positive=True) == abs(pos.net)
        ):
            raise PortfolioCheck("pending_order")
        closing.add(s)
    if (
        not closing
        or total.normal > equity * TOTAL_NORMAL
        or total.backup > equity * TOTAL_BACKUP
        or total.margin > equity * GROSS
        or total.notional > equity * GROSS * DRIFT_FACTOR
        or account.balance.available < equity * LIMITS.reserve_rate
    ):
        raise PortfolioCheck("risk_cap")
    return closing


def validate(account, book, now, *, limit=MAX_COINS, strategy=None):
    """新增意图和提交前两次检查均用严格原上限，绝不使用续持余量。"""
    positions = _inventory(account, book, now, limit=limit, reconciling=False)
    for pos in account.positions.values():
        signal = exit_signal(strategy, pos.net, pos.average, pos.mark)
        if signal:
            raise PortfolioCheck(signal, "原仓已触及策略退出线，暂缓新增。")
    total = Exposure()
    for own in positions.values():
        total += own
        if not fits(LIMITS, account.balance.equity, own, total):
            raise PortfolioCheck("risk_cap", NO_CAPACITY)
    return total


def settled_margin(account, book):
    # 只认已核实实仓的实际逐仓保证金。未知或仅预占的部分绝不加回可用资金。
    return sum(
        (
            min(pos.margin, number(book[s]["reserve"]["margin"], positive=True))
            for s, pos in account.positions.items()
            if s in book
            and pos.margin
            and not book[s].get("pending")
            and not book[s].get("provisional")
            and book[s].get("holding")
        ),
        D(0),
    )


def cash_plan(funds, held, slots, settled=0):
    # available 已扣除交易所实际占用；先还原已证实部分，再且仅再扣一次完整预占。
    pool = min(funds.equity, funds.available + min(settled, held.margin))
    left = max(D(0), pool - held.margin - held.notional * DEMO_EXIT_COST)
    return pool, pool / slots, left


def budget(funds, held, added, *, slots=1, cash=False, settled=0):
    total = held + added
    if (
        not fits(LIMITS, funds.equity, added, total)
        or type(slots) is not int
        or not 1 <= slots <= MAX_SIGNED
        or (not cash and max(added.notional, added.margin) * slots > funds.equity * GROSS)
        or added.normal * slots > funds.equity * TOTAL_NORMAL
        or added.backup * slots > funds.equity * TOTAL_BACKUP
    ):
        raise PortfolioCheck("risk_cap", NO_CAPACITY)
    if cash:
        pool, seat, left = cash_plan(funds, held, slots, settled)
        cost = added.margin + added.notional * DEMO_EXIT_COST
        ceiling = funds.equity * ENTRY_FACTOR
        for constraint, required in (
            ("seat_gross", added.notional * slots),
            ("total_gross", total.notional),
            ("symbol_gross", added.notional / GROSS),
        ):
            if required > ceiling:
                raise PortfolioCheck("gross_cap", NO_CAPACITY, constraint=constraint)
        if cost > min(seat, left) or total.margin + total.notional * DEMO_EXIT_COST > pool:
            raise PortfolioCheck("available", NO_CAPACITY)
        return
    if total.notional > funds.equity * GROSS:
        raise PortfolioCheck("gross_cap", NO_CAPACITY)
    if total.margin > funds.equity * GROSS:
        raise PortfolioCheck("margin_cap", NO_CAPACITY)
    if added.margin + funds.equity * LIMITS.reserve_rate > funds.available:
        raise PortfolioCheck("available", NO_CAPACITY)


def _limits(funds, positions, *, cash, settled):
    """返回预算状态和需优先退出的具体合约。名义漂移不放宽止损和保证金。"""
    equity = funds.equity
    total = sum(positions.values(), Exposure())
    single = equity * GROSS
    cap = equity if cash else single
    pool = cash_plan(funds, total, 1, settled)[0] if cash else single
    # 真实风险先于名义漂移。单币问题只选择本币；组合超额优先减少占用最大的一仓。
    exits = {}
    for symbol, own in positions.items():
        if own.normal > equity * SINGLE_NORMAL or own.backup > equity * SINGLE_BACKUP:
            exits[symbol] = "risk_cap"
        elif own.notional > single * DRIFT_FACTOR:
            exits[symbol] = "gross_cap"
    remaining = {s: v for s, v in positions.items() if s not in exits}
    while remaining:
        held = sum(remaining.values(), Exposure())
        if held.normal > equity * TOTAL_NORMAL:
            code, key = "risk_cap", "normal"
        elif held.backup > equity * TOTAL_BACKUP:
            code, key = "risk_cap", "backup"
        elif not cash and held.margin > single:
            code, key = "margin_cap", "margin"
        elif cash and held.margin + held.notional * DEMO_EXIT_COST > pool:
            code, key = "available", "margin"
        elif held.notional > cap * DRIFT_FACTOR:
            code, key = "gross_cap", "notional"
        else:
            break
        chosen = max(remaining, key=lambda s: (getattr(remaining[s], key), s))
        exits[chosen] = code
        del remaining[chosen]
    if exits:
        return next(
            code
            for code in ("risk_cap", "available", "margin_cap", "gross_cap")
            if code in exits.values()
        ), exits
    if not cash and funds.available < equity * LIMITS.reserve_rate:
        # 常规比例模式保留原门槛，不假设退出一仓能释放多少可用保证金。
        return "available", {}
    if any(v.notional > single for v in positions.values()):
        return "symbol_drift", {}
    if total.notional > cap:
        return "drift", {}
    if (
        total.notional >= (cap * ENTRY_FACTOR if cash else cap)
        or (cash and total.margin + total.notional * DEMO_EXIT_COST >= pool)
        or (
            not cash and (total.margin >= single or funds.available <= equity * LIMITS.reserve_rate)
        )
        or total.normal >= equity * TOTAL_NORMAL
        or total.backup >= equity * TOTAL_BACKUP
    ):
        return "full", {}
    return "open", {}


def maintenance(account, book, now, *, limit, cash, reconciling=True):
    positions = _inventory(account, book, now, limit=limit, reconciling=reconciling)
    settled = settled_margin(account, book) if cash else D(0)
    return _limits(account.balance, positions, cash=cash, settled=settled)


def summary(account, book, now, *, limit=MAX_COINS, proofs=None, cash=False):
    risk_book = reserve_view(account, book, proofs or {}, now)
    total = Exposure()
    items = []
    entry_fees = D(0)
    for symbol, leg in sorted(book.items()):
        pos = account.positions.get(symbol)
        held, pending = leg.get("holding"), leg.get("pending")
        own = exposure(leg, pos)
        total += own
        covered = bool(
            held
            and pos
            and pos.net == number(held["net"], signed=True)
            and scoped(account, symbol).covered(held, now)
        )
        reserved = bool(pending and not risk_book[symbol].get("pending"))
        reference = held or pending
        allocation = {}
        if cash:
            leverage = leg["leverage"]
            if type(leverage) is not int or not 1 <= leverage <= 10:
                raise Rejected(UNVERIFIED)
            planned = number(leg["reserve"]["notional"], positive=True)
            entry_fees += planned * DEMO_ENTRY_FEE
            allocation = {
                "plannedMargin": amount(planned / leverage),
                "plannedNotional": amount(planned),
                "leverage": leverage,
            }
        items.append(
            {
                **allocation,
                "instId": symbol,
                "exitAt": reference["exitAt"],
                "extensions": leg.get("extensions", 0),
                "reviewedAt": leg.get("reviewedAt"),
                "firstOpenedAt": held["openedAt"] if held and "openedAt" in held else None,
                "covered": covered,
                "receiptReserved": reserved,
                "protectionAlert": leg.get("protectionAlert") or leg.get("issue"),
                "normalPx": reference["normal"],
                "backupPx": held["backup"]
                if held
                else pending["body"]["attachAlgoOrds"][0]["slTriggerPx"],
                "reservedMargin": amount(own.margin),
                "riskNormal": amount(own.normal),
                "riskBackup": amount(own.backup),
                "gross": amount(own.notional),
                "margin": amount(pos.margin) if pos else None,
                "notional": amount(abs(pos.net) * pos.mark * number(leg["face"], positive=True))
                if pos
                else None,
                "report": pending["state"] if pending else leg["report"],
                "reducing": bool(leg.get("exitBlocked")),
                "quantity": pending["body"]["sz"] if pending else leg["quantity"],
                "filled": pending["accFillSz"] if pending else leg["filled"],
                "direction": leg["direction"],
                **{
                    k: leg[k]
                    for k in ("targetQty", "plannedQty", "sizeReason", "sizeCaps")
                    if k in leg
                },
            }
        )
    eq = account.balance.equity
    settled = settled_margin(account, book) if cash else D(0)
    cash_values = {}
    if cash:
        pool, seat, left = cash_plan(account.balance, total, limit, settled)
        cash_values = {
            "cashPool": amount(pool),
            "cashPerSeat": amount(seat),
            "cashRemaining": amount(left),
            "cashReserve": amount(entry_fees + total.notional * DEMO_EXIT_COST),
            "exitReserve": amount(total.notional * DEMO_EXIT_COST),
            "usedMargin": amount(sum((p.margin for p in account.positions.values()), D(0)))
            if all(p.margin is not None for p in account.positions.values())
            else None,
        }
    issue = None
    state = None
    try:
        state, _ = maintenance(account, book, now, limit=limit, cash=cash, reconciling=False)
    except PortfolioCheck as exc:
        issue = exc.code
    except Rejected:
        issue = "risk_data"
    cap = eq if cash else eq * GROSS
    isolated = False
    if any(item["receiptReserved"] for item in items):
        try:
            validate(account, risk_book, now, limit=limit)
            budget(account.balance, total, Exposure(), cash=cash, settled=settled)
        except Rejected:
            pass
        else:
            isolated = True
    # 只有短时间内已明确受理的回执可以显示为常规核验，未知和失效保护不得降级。
    pending = [leg["pending"] for leg in book.values() if leg.get("pending")]
    checking = (
        bool(pending)
        and set(account.positions) <= set(book)
        and not account.orders
        and len(account.stops)
        == sum(
            len((book[i["instId"]].get("holding") or {}).get("parts", [None]))
            for i in items
            if i["covered"] or i["receiptReserved"]
        )
        and all(
            row["state"] == "accepted"
            and type(row.get("submittedAt")) is int
            and -1000 <= now - row["submittedAt"] < 15_000
            for row in pending
        )
        and all(
            not book[i["instId"]].get("issue")
            and (
                i["covered"]
                or i["receiptReserved"]
                or (i["report"] == "accepted" and i["instId"] not in account.positions)
            )
            for i in items
        )
    )
    return {
        "checkingReceipt": checking,
        "independentReview": isolated,
        "items": items,
        "limit": limit,
        "riskNormal": amount(total.normal),
        "riskBackup": amount(total.backup),
        "reservedMargin": amount(total.margin),
        "gross": amount(total.notional),
        "grossLimit": amount(cap),
        "grossExcess": amount(max(D(0), total.notional - cap)),
        "budgetState": state,
        "verificationIssue": issue,
        **cash_values,
        "normalLimit": amount(eq * TOTAL_NORMAL),
        "backupLimit": amount(eq * TOTAL_BACKUP),
        "verified": issue is None,
    }
