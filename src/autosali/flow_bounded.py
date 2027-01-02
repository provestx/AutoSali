"""签名常规预算的模拟探索。每格一席、无加仓，不授予满仓或账户操作能力。"""

from dataclasses import replace
from decimal import ROUND_CEILING
from decimal import Decimal as D

from .abi.runtime import Round, Snapshot
from .demo_experiment_risk import _limit
from .flow_orders import INVALID
from .updates.payload import require


def evaluate(orders, account, book, market, extra, now, positions, counts):
    from .flow_directional import costs, entry_depth, tradable

    run = orders.run
    w, rule, t = run.bounded, run.rule, orders._last
    require(
        w.target <= t
        and t + 900000 < w.until
        and not w.adds
        and not w.inventory
        and run.seats == rule.maxPositions == 1
        and not run.settings.get("fullBudget")
        and run.pair["moduleChoice"]["bounded"]["pin"] == w.pin,
        INVALID,
    )
    selected = tradable(orders.pool, market, extra, orders.sent, counts)
    r = Round(Snapshot(orders.cap, rule, run.seats), t, selected)
    orders.cost, orders.entry_limits, orders.reviews = {}, {}, {}
    budget = account.balance.equity * rule.targetBps / 10000
    candidates, held = {}, {}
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
            units = cap // (unit * q.lot) * q.lot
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
        if why:
            counts["合约·" + why] += 1
        if name not in positions and not why:
            candidates[name] = net
        orders.entry_limits[name] = cap, units
        orders.cost[name] = (ongoing, cap)
        if name in positions:
            held[name] = not why, net
        else:
            accepted = not why and not positions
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
    counts["可新增"] = len(r.ranked())
    return r
