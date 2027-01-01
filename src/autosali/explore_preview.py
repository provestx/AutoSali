"""只回放已有快照。不能提交委托，不把候选张数计入实际占用。"""

from dataclasses import dataclass, replace
from decimal import Decimal as D

from . import demo_portfolio as portfolio
from .abi.contracts import Portfolio
from .abi.explore import ERROR, Window
from .demo_experiment_risk import FULL, QUOTE_MS, proposal
from .flow_directional import costs, inputs, journal
from .models import Side
from .risk.portfolio import DEMO_EXIT_COST
from .risk.sizing import add_limit, break_even, covered
from .strategies.intent import BUFFER, IMPACT
from .updates.payload import require


@dataclass(frozen=True)
class Tape:
    at: int
    symbol: str
    rows: dict

    def server_ms(self):
        return self.at

    def get(self, endpoint, **query):
        require(
            query.get("instId", self.symbol) == self.symbol
            and query.get("instFamily", self.symbol[:-5]) == self.symbol[:-5],
            ERROR,
        )
        return self.rows[endpoint]


def preview(
    w: Window, material, forecast, committed, account, book, *, now, products, snapshots, fees
):
    """全局检查只做一次。返回按净额排序的备选，最多取首名，再次评估须换新账本。"""
    require(
        w.target == forecast.target_ms
        and w.target <= now < w.target + 60000
        and material.digest == w.manifest
        and material.entries[1]["artifactSha256"] == w.model
        and 0 <= now - account.read_at_ms < QUOTE_MS
        and len(book) < w.seats,
        ERROR,
    )
    held = portfolio.validate(account, book, now, limit=w.seats)
    settled = portfolio.settled_margin(account, book)
    cap, signals = inputs(material, w.module, forecast, journal(book), now, committed)
    require(cap.digest == w.model and cap.scope in ("offline", "okx-demo"), ERROR)
    funds = account.balance
    require(
        funds.equity > 0
        and funds.available > 0
        and held.notional * 10000 < funds.equity * w.gross_bps,
        ERROR,
    )
    rule = replace(w.module.rule, coverCosts=False)
    choices = {}
    skipped = {}
    for name, (p, row) in signals.items():
        if name in book:
            skipped[name] = "原仓另行复评"
            continue
        try:
            product = products[name]
            tape, q = snapshots[name]
            require(
                q.symbol == name and q.fee_bps <= 5 and (q.ask - q.bid) * 10000 <= q.mark * 10,
                "价差或费用不符",
            )
            require(
                type(tape) is Tape
                and 0 <= now - tape.at < QUOTE_MS
                and tape.symbol == name
                and (
                    product.symbol,
                    product.contract_value,
                    product.lot,
                    product.minimum,
                    product.tick,
                )
                == (q.symbol, q.face, q.lot, q.minimum, q.tick),
                "模拟规格不一致",
            )
            unit = q.face * q.mark
            ongoing, total, capacity = costs(p, row, q, fees[name], now, unit * q.minimum)
            # 只在已单独授权的离线分支检查毛方向。保留常规策略原件和实际成本。
            intent = rule.decide(p, Portfolio((), w.seats, total), cap)
            require(intent.action == "enter", "方向、收益或尾部不合格")
            ceiling = min(
                funds.equity * w.gross_bps / 10000 - held.notional,
                funds.equity * (w.review.perSymbolBps if w.review else 2500) / 10000,
                capacity,
                unit * min(q.ask_units, q.bid_units),
            )
            bps = int(ceiling * 10000 / funds.equity)
            sizing = {}
            order, _ = proposal(
                replace(tape, at=now),
                funds,
                "buy" if intent.target_bps > 0 else "sell",
                w.target,
                symbol=name,
                reference=q.mark,
                other=held,
                target_percent=FULL,
                slots=w.seats,
                settled=settled,
                target_bps=bps,
                sizing=sizing,
            )
            require(
                order.signal.instrument == product
                and order.reservation.notional <= ceiling
                and order.ioc
                and not order.reduce_only
                and order.side * intent.target_bps > 0,
                ERROR,
            )
            portfolio.budget(
                funds, held, order.reservation, slots=w.seats, cash=True, settled=settled
            )
            mark = order.signal.terms.mark
            fee, spread, slip = (
                D(sizing[k]) for k in ("entryFeeBps", "entrySpreadBps", "entrySlipBps")
            )
            drag = max(D(0), (order.price - mark) * order.side) * 10000 / mark
            actual = max(
                total,
                ongoing
                + BUFFER
                + 2 * max(fee + spread + max(IMPACT, slip), drag + fee * order.price / mark),
            )
            net = abs(p.mean) - actual
            require(net >= -w.loss_bps, "超出探索成本差额")
            choices[name] = (
                p,
                actual,
                {
                    "operation": "explore.open",
                    "pin": w.pin,
                    "target": w.target,
                    "symbol": name,
                    "side": int(order.side),
                    "leverage": order.leverage,
                    "plannedNotional": str(order.reservation.notional),
                    "quantity": str(order.quantity),
                    "limit": str(order.price),
                    "estimatedCostBps": str(actual),
                    "ceilingBps": bps,
                    "estimatedNetBps": str(net),
                    "exitReserve": str(order.reservation.notional * DEMO_EXIT_COST),
                    "sizing": sizing,
                },
            )
        except (ValueError, KeyError, ArithmeticError, TypeError) as exc:
            skipped[name] = (
                str(exc) if isinstance(exc, ValueError) else "缺失或无效的合约、报价或费用"
            )
    ranked = w.module.rule.rank([(p, c) for p, c, _ in choices.values()])
    return [choices[p.symbol][2] for p, _ in ranked], skipped


def stage_limit(
    w,
    product,
    side,
    *,
    previous,
    pin,
    first,
    added,
    count,
    held,
    average,
    mark,
    entry,
    normal,
    backup,
    paid,
    fee,
    slippage,
    protected,
    settled,
    strong=None,
):
    """分级增仓仅计算保本数量上界。没有连续保护、真实回执及独立复核不得发单。"""
    require(
        w.adds
        and (w.review is None or strong is True)
        and pin == w.pin
        and type(previous) is int
        and previous < w.target
        and protected is True
        and settled is True
        and isinstance(side, Side)
        and type(count) is int
        and count >= 0
        and (count > 0 or added == 0)
        and added <= first
        and not any(n % product.lot for n in (first, added, held))
        and first > 0
        and 0 < held <= first + added
        and side * (mark - average) > 0
        and side * (mark - normal) > 0
        and side * (mark - backup) > 0,
        ERROR,
    )
    qty = add_limit(first, added, count, w.adds, product.lot)
    require(qty >= product.minimum and entry > 0 and fee >= 0 and paid >= 0, ERROR)
    total = held + qty
    basis = (average * held + entry * qty) / total
    floor = break_even(
        product,
        side,
        basis,
        total,
        paid + entry * qty * product.contract_value * fee,
        fee,
        slippage,
    )
    require(covered(side, normal, backup, floor), "双重保护未覆盖合并成本")
    return qty
