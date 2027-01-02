"""签名常规预算的模拟探索。逐币独立、无加仓，不授予满仓或账户操作能力。"""

from dataclasses import replace
from decimal import ROUND_CEILING
from decimal import Decimal as D

from . import demo_portfolio as portfolio
from .abi.runtime import Round, Snapshot
from .demo_experiment_risk import _limit
from .flow_orders import INVALID
from .risk.sizing import affordable_lots
from .updates.payload import require


def gross_limit(run):
    return min(run.bounded.gross_bps, run.seats * run.rule.targetBps)


def evaluate(orders, account, book, market, extra, now, positions, counts):
    from .flow_directional import costs, entry_depth, tradable

    run = orders.run
    w, rule, t = run.bounded, run.rule, orders._last
    require(
        w.target <= t
        and t + 900000 < w.until
        and not w.adds
        and not w.inventory
        and 1 <= run.seats <= w.seats <= rule.maxPositions <= 5
        and not run.settings.get("fullBudget")
        and run.pair["moduleChoice"]["bounded"]["pin"] == w.pin,
        INVALID,
    )
    selected = tradable(orders.pool, market, extra, orders.sent, counts)
    r = Round(Snapshot(orders.cap, rule, run.seats), t, selected)
    orders.cost, orders.entry_limits, orders.reviews = {}, {}, {}
    equity = account.balance.equity
    used = sum(portfolio.exposure(leg, account.positions[s]).notional for s, leg in book.items())
    remaining = max(D(0), equity * gross_limit(run) / 10000 - used)
    budget = equity * rule.targetBps / 10000
    candidates, held, reserve = {}, {}, {}
    for name, (p, row) in selected.items():
        q = market[name]
        try:
            ongoing, total, capacity = costs(
                p, row, q, extra[name], now, q.minimum * q.face * q.mark
            )
            total = total.quantize(D("1e-16"), rounding=ROUND_CEILING)
            require(0 <= total <= 10000)
            price = _limit(q.ask if p.mean > 0 else q.bid, 1 if p.mean > 0 else -1, q.tick)
            unit = q.face * max(q.mark, price)
            cap = min(budget, capacity, entry_depth(q, p.mean) * unit)
            if name not in positions:
                cap = min(cap, remaining)
            units = affordable_lots(cap, unit, q.lot)
            i = r.register(name, p, orders.committed, positions, total)
        except (ValueError, ArithmeticError, KeyError, TypeError):
            counts["合约·行情或费用不符"] += 1
            continue
        net = abs(p.mean) - total
        long = p.mean > 0
        vote = p.probability * 10000
        why = None
        if not p.mean or (vote - 5000) * p.mean <= 0:
            why = "方向不一致"
        elif (long and vote < rule.longProbBps) or (not long and vote > rule.shortProbBps):
            why = "概率不足"
        elif (long and p.q05 < -rule.tailBps) or (not long and p.q95 > rule.tailBps):
            why = "尾部风险"
        elif net < -w.loss_bps:
            why = "净收益不足"
        elif units < q.minimum:
            why = "容量不足"
        # 备用信号不改变持仓复评，不以其他期限替代本格成本或尾界。
        if (
            why == "方向不一致"
            and p.mean
            and vote != 5000
            and getattr(w.module, "confirm", False)
            and name not in positions
            and not orders.attempts
            and not orders.sent
            and units >= q.minimum
            and net >= -w.loss_bps
            and (-p.q05 if long else p.q95) <= rule.tailBps
        ):
            reserve[name] = net
        if why:
            counts["合约·" + why] += 1
        if name not in positions and not why:
            candidates[name] = net
        orders.entry_limits[name] = cap, units
        orders.cost[name] = (ongoing, cap)
        if name in positions:
            held[name] = not why, net
        else:
            accepted = not why and len(positions) < run.seats and name not in orders.attempts
            intent = replace(
                i,
                strategy=w.pin,
                action="enter" if accepted else "skip",
                target_bps=(rule.targetBps if long else -rule.targetBps) if accepted else 0,
                reason="accepted" if accepted else "direction_or_cost",
            )
            r.decisions[name] = replace(r.decisions[name], intent=intent)
    for name in positions.keys() & r.decisions.keys():
        d = r.decisions[name]
        leg = book[name]
        if leg.get("lastTarget") == t:
            # 同格续持已落账。继续筛选空席时不能再次累计反向次数。
            intent = replace(
                d.intent,
                strategy=w.pin,
                action="hold",
                target_bps=positions[name],
                reason=leg["reviewReason"],
            )
            r.decisions[name] = replace(d, intent=intent)
            counts["续持"] += 1
            continue
        strong, net = held[name]
        keep, count, reason = w.review.decide(
            aligned=d.prediction.mean if positions[name] > 0 else -d.prediction.mean,
            streak=leg.get("oppositeStreak", 0),
            strong=strong,
            reverse_net=net,
            alternative_net=max(candidates.values(), default=None),
            exit_cost=d.cost / 2,
        )
        orders.reviews[name] = {"oppositeStreak": count, "lastTarget": t, "reviewReason": reason}
        intent = replace(
            d.intent,
            strategy=w.pin,
            action="hold" if keep else "exit",
            target_bps=positions[name] if keep else 0,
            reason=reason,
        )
        r.decisions[name] = replace(d, intent=intent)
        counts["续持" if keep else "退出"] += 1
    if getattr(w.module, "confirm", False):
        counts["原生候选"] = len(candidates)
        if candidates:
            orders.native_target = t
        counts["辅助确认入选"] = 0
    if (
        not candidates
        and getattr(orders, "native_target", None) != t
        and reserve
        and len(positions) < run.seats
        and not any(
            s not in r.decisions or r.decisions[s].intent.action != "hold" for s in positions
        )
    ):
        # 每格最多一次辅助尝试；原生通过后复价或账户拒绝不触发替补。
        forecast = orders.frozen_forecast
        confirmed = {}
        for group in forecast.groups:
            name = group.receipt.symbol
            if name not in reserve:
                continue
            p = r.decisions[name].prediction
            try:
                _, aux, *_ = group.require_current(
                    target_ms=t, now_ms=now, uncertainty_ms=group.receipt.uncertainty_ms
                )
            except ValueError:
                continue
            vote = aux.probability * 10000
            if (
                aux.symbol == name == p.symbol
                and aux.target_ms == p.target == t
                and aux.input_sha256 == forecast.input_sha256
                and aux.horizon_seconds == 1800
                and aux.mean_bps * p.mean > 0
                and (vote - 5000) * p.mean > 0
                and (vote >= rule.longProbBps if p.mean > 0 else vote <= rule.shortProbBps)
            ):
                confirmed[name] = reserve[name]
        counts["同格双确认"] = len(confirmed)
        if confirmed:
            name = min(confirmed, key=lambda s: (-confirmed[s], r.decisions[s].cost, s))
            d = r.decisions[name]
            target = rule.targetBps if d.prediction.mean > 0 else -rule.targetBps
            r.decisions[name] = replace(
                d, intent=replace(d.intent, action="enter", target_bps=target, reason="accepted")
            )
            counts["辅助确认入选"] = 1
    counts["可新增"] = len(r.ranked())
    return r
