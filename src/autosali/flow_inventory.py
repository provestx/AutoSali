"""已确认的模拟探索规则。复评和新增分别消费，额度不跨格复用。"""

from dataclasses import replace
from decimal import ROUND_CEILING
from decimal import Decimal as D

from . import demo_portfolio as portfolio
from .abi.contracts import Intent
from .abi.runtime import Decision, Round, Snapshot
from .demo_experiment_risk import _limit
from .flow_orders import INVALID, UNSAFE, number
from .risk.sizing import affordable_lots
from .strategies.inventory import Opportunity, allocate
from .updates.payload import require


class InventoryRound(Round):
    def validate(self, symbol, intent, now, occupied, *, verified, scope):
        if intent.action != "add":
            return super().validate(symbol, intent, now, occupied, verified=verified, scope=scope)
        require(symbol in self.decisions and symbol not in self.consumed, INVALID)
        d = self.decisions[symbol]
        require(
            verified is True
            and d.intent == intent
            and intent.symbol == symbol
            and symbol in occupied
            and self.snapshot.capability.scope == scope == d.prediction.scope
            and type(now) is int
            and self.target
            <= now
            < min(self.target + 60000, d.prediction.expires, intent.review_at)
            and intent.target_bps * number(occupied[symbol]["holding"]["net"], signed=True) > 0,
            INVALID,
        )
        return intent


def evaluate(orders, account, book, market, extra, now, positions, counts):
    from .flow_directional import costs, entry_depth, tradable

    run = orders.run
    w = run.exploration
    t = orders._last
    profile = w.inventory
    stamp, tape = run.market.inventory_tape
    require(
        stamp == t
        and w.target <= t
        and t + 900000 < w.until
        and w.seats == run.seats
        and run.pair["moduleChoice"]["explore"]["pin"] == w.pin,
        INVALID,
    )
    selected = tradable(orders.pool, market, extra, orders.sent, counts, tape)
    r = InventoryRound(Snapshot(orders.cap, run.rule, run.seats), t, selected)
    equity = account.balance.equity
    locked = D(0)
    held = {}
    for s, leg in book.items():
        pos = account.positions[s]
        require(
            pos.margin is not None and pos.margin > 0 and leg.get("inventoryPin") == w.pin, UNSAFE
        )
        locked += pos.margin
        held[s] = portfolio.exposure(leg, pos).notional
    left = max(D(0), equity * w.gross_bps / 10000 - max(sum(held.values()), locked))
    if locked * 10000 >= profile.maintainBps * equity and not orders.sent:
        left = D(0)
    rows = {}
    orders.cost = {}
    orders.reviews = {}
    for name, (p, row) in selected.items():
        q = market[name]
        try:
            p.check(orders.cap, name, t)
            run.rule.accepts(orders.cap, name, t)
            require(
                p.issued <= orders.committed < t and p.mean != 0 and row["exit_risk"] is not None
            )
            friction, volume = profile.market(tape[name], q)

            price = _limit(q.ask if p.mean > 0 else q.bid, 1 if p.mean > 0 else -1, q.tick)
            unit = q.face * max(q.mark, price)
            ongoing, total, capacity = costs(
                p, row, q, extra[name], now, q.minimum * q.face * q.mark
            )
            capacity = min(
                capacity,
                min(volume, entry_depth(q, p.mean)) * unit,
                equity * w.review.perSymbolBps / 10000,
            )
            capacity = affordable_lots(capacity, unit, q.lot) * unit
            require(0 <= total <= 10000)
        except (ValueError, ArithmeticError, KeyError, TypeError, IndexError):
            counts["合约·行情或费用不符"] += 1
            continue
        net = abs(p.mean) - total
        strong = (
            (p.probability - D(".5")) * p.mean > 0
            and net >= -w.loss_bps
            and capacity >= q.minimum * unit
        )
        if name not in book:
            if (p.probability - D(".5")) * p.mean <= 0:
                counts["合约·方向不一致"] += 1
            elif net < -w.loss_bps:
                counts["合约·净收益不足"] += 1
            elif capacity < q.minimum * unit:
                counts["合约·容量不足"] += 1
        rows[name] = (p, q, unit, friction, net, capacity, strong, total)
        orders.cost[name] = (ongoing, capacity)
    alternative = max((v[4] for s, v in rows.items() if s not in book and v[6]), default=None)
    options = []
    due = any(x["holding"]["exitAt"] <= t for x in book.values())
    for s, (p, q, unit, friction, net, capacity, strong, total) in rows.items():
        leg = book.get(s)
        room = capacity
        action = "skip"
        reason = "direction_or_cost"
        if leg:
            pos = account.positions[s]
            aligned = p.mean if pos.net > 0 else -p.mean
            if leg.get("lastTarget") == t:
                keep, count, reason = True, leg["oppositeStreak"], leg["reviewReason"]
            else:
                keep, count, reason = w.review.decide(
                    aligned=aligned,
                    streak=leg.get("oppositeStreak", 0),
                    strong=strong,
                    reverse_net=net,
                    alternative_net=alternative,
                    exit_cost=D(5 + profile.normalSlipBps),
                )
            orders.reviews[s] = {"oppositeStreak": count, "lastTarget": t, "reviewReason": reason}
            action = "hold" if keep else "exit"
            room = min(capacity - held[s], abs(pos.net) * unit)
            strong = (
                strong
                and keep
                and aligned > 0
                and leg.get("lastTarget") == t
                and leg.get("lastIncrease", t) < t
                and leg.get("adds", 0) < w.adds
                and not leg.get("partialEntry")
            )
        if strong and not due and s not in orders.attempts and room > 0:
            options.append(
                Opportunity(
                    s, bool(leg), capacity, friction, net, unit * q.lot, unit * q.minimum, room
                )
            )
        i = Intent(
            run.rule.id,
            run.rule.version,
            w.pin,
            p.model,
            s,
            t,
            p.horizon,
            p.mode,
            action,
            positions[s] if action == "hold" else 0,
            t + 900000,
            profile.stopBps,
            profile.takeBps,
            "isolated-inventory.v1",
            reason,
        )
        r.decisions[s] = Decision(p, orders.committed, total, i)
    plan = allocate(options, left, run.seats - len(book))
    if not due and orders.frozen_plan is None:
        orders.frozen_plan = plan
    orders.caps = {}
    orders.entry_limits = {}
    for s, value in (orders.frozen_plan or {}).items():
        if s not in plan:
            continue

        cap = min(
            w.review.perSymbolBps,
            int((min(value, plan[s]) * 10000 / equity).to_integral_value(rounding=ROUND_CEILING)),
        )
        if not cap:
            continue
        d = r.decisions[s]
        # 基点上取整只用于意图。二次报价必须同时遵守精确金额和首轮可用张数。
        amount = min(value, plan[s])
        unit = rows[s][2]
        lot = market[s].lot
        orders.entry_limits[s] = (amount, affordable_lots(amount, unit, lot))
        orders.cost[s] = (orders.cost[s][0], amount)
        orders.caps[s] = cap
        i = replace(
            d.intent,
            action="add" if s in book else "enter",
            target_bps=cap if d.prediction.mean > 0 else -cap,
            reason="accepted",
        )
        r.decisions[s] = replace(d, intent=i)
    counts["可新增"] = len(orders.caps)
    return r
