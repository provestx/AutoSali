"""逐分钟的独立组合账本。下单意图只交给内存撮合，无法访问 OKX。"""

from collections import Counter
from dataclasses import dataclass
from decimal import Decimal as D

from autosali.ledger.book import Book
from autosali.ledger.types import Entry, Fill, Order, Protection, Reason
from autosali.market import DAY, FIVE, HOUR
from autosali.models import Side
from autosali.okx.notices import DELISTINGS
from autosali.okx.wire import Rejected
from autosali.risk.portfolio import Denied, ioc_price
from autosali.strategy import Candidate, Score, correlation, next_candidate, target

from .dataset import Tape
from .execution import Config, match, round_tick
from .limits import Holding, limits
from .prepare import MINUTE

START_CASH = D(10000)
ZERO = D(0)


@dataclass
class Result:
    summary: dict
    orders: list[dict]
    signals: list[dict]
    equity: list[tuple[int, D]]
    events: list[dict]


class Trial:
    def __init__(self, tape: Tape, cfg: Config):
        self.tape = tape
        self.cfg = cfg
        self.book = Book("offline-" + cfg.group, cfg.limits(), reconciled=True)
        self.cash = START_CASH
        self.fees = self.accrued = self.turnover = self.impact = self.extra_cost = ZERO
        self.max_excess = self.max_normal = self.max_backup = ZERO
        self.excess_minutes = self.extra_count = 0
        self.was_over = False
        self.cap_hits = 0
        self.peak = START_CASH
        self.peak_time = self.draw_start = self.recovery = 0
        self.drawdown = ZERO
        self.dip_equity = START_CASH
        self.max_names = 0
        self.shortfalls = set()
        self.orders = []
        self.events = []
        self.signals = []
        self.curve = []
        self.weak = Counter()
        self.scores = {}
        self.raw = []
        self.returns = {}
        self.last_hour = None
        self.total_candidates = 0
        self.ignored = 0
        self.marks = {}
        self.exit_at = {}
        self.budget_evals = 0
        self.overlaps = {}

    def equity(self):
        return self.cash + sum(
            (p.mark - p.average) * p.quantity * p.instrument.contract_value * p.side
            for p in self.book.positions.values()
        )

    def available(self):
        return max(ZERO, self.equity() - sum(p.risk().margin for p in self.book.positions.values()))

    def vector(self, symbol):
        if symbol not in self.returns:
            self.returns[symbol] = self.tape.returns(symbol, self.last_hour, self.cfg.length)
        return self.returns[symbol]

    def guard(self, symbol, at):
        p = self.book.positions[symbol]
        estimate = self.cfg.terms(max(D(1), self.equity()), ZERO, p.mark, p.side)
        proof = Protection(
            symbol,
            Side(-p.side),
            p.backup,
            p.quantity,
            "mark",
            True,
            True,
            True,
            f"offline{len(self.orders)}",
            at,
        )
        self.book.verify(
            symbol,
            proof,
            at,
            liquidation=estimate.liquidation[p.leverage],
            dynamic_buffer=estimate.dynamic_buffer,
            mark=p.mark,
        )
        if not p.safety_checked:
            self.shortfalls.add("强平代理复核失败")
            self.book.request_exit(symbol, ZERO, Reason.EMERGENCY)

    def process_order(self, o: Order, at: int, reference: D, reason: str):
        product = self.tape.instruments[o.symbol]
        past = self.tape.quote(o.symbol, at - MINUTE)
        capacity = past[4] if past else ZERO
        if past is None:
            self.shortfalls.add("缺少前一完整分钟的成交量")
        qty, price = match(
            reference, o.side, o.quantity, capacity, product.tick, product.lot, o.price, self.cfg
        )
        self.book.receipt(o.client_id, "R" + str(len(self.orders) + 1))
        net = cost = fee = ZERO
        if qty:
            face = product.contract_value
            fee = qty * price * face * self.cfg.fee
            cost = qty * (price - reference) * face * o.side
            if o.reduce_only:
                pos = self.book.positions[o.symbol]
                net = pos.side * (price - pos.average) * qty * face
            self.cash += net - fee
            self.fees += fee
            self.turnover += qty * price * face
            self.impact += cost
            if reason == Reason.CAP.value:
                self.extra_cost += fee + cost
                self.extra_count += 1
            self.book.fill(Fill("T" + str(len(self.orders) + 1), o.client_id, qty, price, fee, at))
        pos = self.book.positions.get(o.symbol)
        actual = pos.quantity * pos.side if pos else ZERO
        if not self.book.reconcile_order(
            o.client_id, cumulative=qty, actual=actual, terminal=True, no_orders=True, at=at
        ):
            raise Denied("离线撮合与净仓不一致")
        if actual:
            pos.mark = reference
            self.guard(o.symbol, at)
        if actual == 0:
            self.weak.pop(o.symbol, None)
        if o.reduce_only:
            self.exit_at[o.symbol] = at
        self.orders.append(
            {
                "时间": at,
                "编号": o.client_id,
                "合约": o.symbol,
                "原因": reason,
                "只减仓": o.reduce_only,
                "委托": o.quantity,
                "成交": qty,
                "价格": price,
                "信号价": self.scores[o.symbol].close if o.signal else None,
                "方向": o.side.name,
                "限价": o.price,
                "手续费": fee,
                "冲击": cost,
                "杠杆": o.leverage if not o.reduce_only else None,
                "已实现": net,
                "余仓": actual,
            }
        )

    def mark_and_fund(self, at: int):
        for s, p in self.book.positions.items():
            quote = self.tape.quote(s, at)
            if quote is None:
                self.shortfalls.add("持仓行情缺失")
                self.book.fault(at)
                continue
            p.mark = quote[0]
            if s in self.tape.rates.get(at, {}):
                rate = self.tape.rates[at][s]
                if rate is None:
                    raise Denied("持仓跨越缺失资金费的结算时刻，试验无有效结果")
                charge = p.quantity * p.instrument.contract_value * p.mark * p.side * rate
                self.accrued += charge
                p.paid_costs += max(ZERO, charge)
                self.cash -= charge

    def on_hour(self, at: int):
        self.last_hour = at
        self.returns.clear()
        self.overlaps.clear()
        self.book.pool = set(self.tape.members[at])
        self.scores = self.tape.scores[at]
        self.raw = []
        for s in sorted(self.book.pool | set(self.book.positions)):
            score = self.scores.get(s)
            if score is None:
                self.shortfalls.add("评分或排序数据缺失")
                continue
            side = score.signal(self.cfg.score)
            p = self.book.positions.get(s)
            if p:
                if s not in self.book.pool and not score.strong(p.side, self.cfg.score):
                    self.weak[s] += 1
                else:
                    self.weak[s] = 0
                if self.weak[s] >= self.cfg.weak_periods:
                    self.book.request_exit(s, ZERO, Reason.OFF_POOL)
                if side and side != p.side:
                    self.book.signal_on_position(s, p.version, side, at)
                    continue
            if side is not None:
                self.raw.append((score, side))
        self.total_candidates += len(self.raw)

    def enter(self, score: Score, side: Side, at: int):
        s = score.symbol
        cfg = self.cfg
        i = self.tape.instruments[s]
        quote = self.tape.quote(s, at)
        if quote is None:
            raise Denied("缺少信号后的报价")
        mark = quote[0]
        price = ioc_price(side, score.close, score.atr, cfg.ioc_atr, cfg.entry_cap, i.tick)
        p = self.book.positions.get(s)
        if p:
            normal, backup = p.normal, p.backup
        else:
            normal = round_tick(
                score.close - side * score.atr * cfg.normal_atr, i.tick, side == Side.LONG
            )
            backup = round_tick(
                score.close - side * score.atr * cfg.backup_atr, i.tick, side == Side.LONG
            )
        if min(normal, backup) <= 0:
            raise Denied("止损价格无效")
        terms = cfg.terms(self.equity(), self.available(), mark, side)
        e = Entry(
            i,
            side,
            self.book.version,
            score.at_ms,
            terms.equity / (mark * i.contract_value),
            price,
            normal,
            backup,
            terms,
            score.strong(side, cfg.score),
        )
        self.budget_evals += 1
        order = self.book.reserve(e, at)
        risk = order.reservation
        for pos in self.book.positions.values():
            risk += pos.risk()
        self.max_normal = max(self.max_normal, risk.normal / terms.equity)
        self.max_backup = max(self.max_backup, risk.backup / terms.equity)
        return order, mark, "加仓" if p else "开仓"

    def entries(self, at: int):
        if not self.raw:
            return
        pool = self.book.pool
        signals = {s.symbol: (s, side) for s, side in self.raw}
        slots = target(
            [self.scores[s] for s in pool if s in self.scores],
            set(signals) | set(self.book.positions),
        )
        choices = [Candidate(s, side, x.points(side), ZERO) for s, (x, side) in signals.items()]
        while choices:
            held = {s: p.side for s, p in self.book.positions.items()}
            new = [x for x in choices if x.symbol not in held]
            adds = sorted(
                [x for x in choices if x.symbol in held], key=lambda x: (-x.score, x.symbol)
            )
            if adds:
                chosen = adds[0]
            else:
                try:
                    vectors = {s: self.vector(s) for s in set(held) | {x.symbol for x in new}}
                    chosen = next_candidate(
                        new, held, vectors, length=self.cfg.length, penalty=self.cfg.penalty
                    )
                except Rejected:
                    self.shortfalls.add("相关性数据不足")
                    self.ignored += len(choices)
                    break
            choices.remove(chosen)
            s = chosen.symbol
            reason = "已产生意图"
            try:
                if self.book.breaker.level or not self.book.reconciled:
                    raise Denied("熔断或数据故障")
                if len(self.scores.keys() & pool) < len(pool):
                    raise Denied("组合排序不可核实")
                if self.exit_at.get(s, -1) >= self.last_hour:
                    raise Denied("退出后须等待新信号")
                if s not in held and len(held) >= slots:
                    raise Denied("达到动态名额")
                if s in held and not self.cfg.max_adds:
                    raise Denied("不加仓对照")
                order, mark, action = self.enter(*signals[s], at)
            except Denied as exc:
                reason = str(exc)
                self.ignored += 1
            else:
                self.process_order(order, at, mark, action)
            self.signals.append(
                {
                    "时间": self.last_hour,
                    "合约": s,
                    "方向": chosen.side.name,
                    "综合分": chosen.score,
                    "结果": reason,
                }
            )
        self.max_names = max(self.max_names, len(self.book.occupied()))

    def overlap(self, s, p):
        highest = ZERO
        for other, q in self.book.positions.items():
            if other == s:
                continue
            key = tuple(sorted((s, other)))
            if key not in self.overlaps:
                try:
                    self.overlaps[key] = correlation(
                        self.vector(s), self.vector(other), self.cfg.length
                    )
                except Rejected:
                    self.shortfalls.add("超限排序缺少相关性")
                    self.overlaps[key] = ZERO
            highest = max(highest, self.overlaps[key] * p.side * q.side)
        return highest

    def check_limits(self, at):
        portfolio = []
        for s, p in self.book.positions.items():
            score = self.scores.get(s)
            portfolio.append(
                Holding(
                    s,
                    p.quantity,
                    p.mark * p.instrument.contract_value,
                    p.instrument.lot,
                    score.points(p.side) if score else ZERO,
                    self.overlap(s, p),
                )
            )
        if not portfolio:
            self.was_over = False
            return
        excess = limits(self.cfg.group, self.equity(), portfolio, self.cfg.severe)
        self.excess_minutes += int(excess.ratio > 0)
        self.cap_hits += int(excess.ratio > 0 and not self.was_over)
        self.was_over = excess.ratio > 0
        self.max_excess = max(self.max_excess, excess.ratio)
        for symbol, target_qty in excess.targets.items():
            self.book.request_exit(symbol, target_qty, Reason.CAP)

    def exit_orders(self, at: int, overrides: dict[str, D]):
        prices = {}
        for s in self.book.exits:
            p = self.book.positions[s]
            quote = self.tape.quote(s, at)
            self.book.exits[s].blocked = quote is None or self.exit_at.get(s) == at
            if self.book.exits[s].blocked:
                continue
            if s in self.scores:
                prices[s] = ioc_price(
                    p.side,
                    p.mark,
                    self.scores[s].atr,
                    self.cfg.ioc_atr,
                    self.cfg.entry_cap,
                    p.instrument.tick,
                    reduce_only=True,
                )
        for o in self.book.dispatch(at, prices):
            s = o.symbol
            self.process_order(
                o,
                at,
                overrides.get(s, self.book.positions[s].mark),
                self.book.exits[s].reason.value,
            )

    def inside(self, at):
        touched = {}
        for s, p in self.book.positions.items():
            q = self.tape.quote(s, at)
            if q is None:
                continue
            opening, high, low, close, _ = q
            adverse = low if p.side == Side.LONG else high
            if p.side * (adverse - p.normal) <= 0:
                emergency = p.side * (adverse - p.backup) <= 0
                reason = Reason.STOP if emergency or p.stage == "initial" else Reason.TRAIL
                self.book.request_exit(s, ZERO, reason)
                trigger = p.backup if emergency else p.normal
                touched[s] = min(opening, trigger) if p.side == Side.LONG else max(opening, trigger)
        if touched:
            self.exit_orders(at, touched)
        for s, p in list(self.book.positions.items()):
            q = self.tape.quote(s, at)
            if not q:
                continue
            _, high, low, close, _ = q
            if s not in self.book.exits and s in self.scores:
                favorable = high if p.side == Side.LONG else low
                self.book.trail(
                    s,
                    at + MINUTE - 1,
                    favorable,
                    self.scores[s].atr,
                    be_r=self.cfg.be_r,
                    trail_r=self.cfg.trail_r,
                    normal_multiple=self.cfg.trail_atr,
                    backup_multiple=self.cfg.backup_trail,
                )
            p.mark = close
            self.guard(s, at + MINUTE - 1)

    def measure(self, at):
        equity = self.equity()
        if equity <= 0:
            raise Denied("离线回放权益非正")
        if equity >= self.peak:
            self.peak = equity
            self.peak_time = at
        draw = 1 - equity / self.peak
        if draw > self.drawdown:
            self.drawdown = draw
            self.dip_equity = self.peak
            self.draw_start = self.peak_time
            self.recovery = None
        if self.recovery is None and equity >= self.dip_equity:
            self.recovery = at - self.draw_start
        if at % FIVE == 0:
            self.curve.append((at, equity))

    def run(self, start: int, end: int) -> Result:
        if (
            start < self.tape.start + 30 * DAY + FIVE
            or start % HOUR
            or end % HOUR
            or end > self.tape.end
            or start >= end
        ):
            raise Denied("研究窗口预热不足或越界")
        self.peak_time = start
        self.curve.append((start, self.cash))
        for n in DELISTINGS:
            if n.published < start:
                self.book.delist(n.symbol, suspended=start >= n.deadline)
        for at in range(start, end, MINUTE):
            for notice in DELISTINGS:
                if at - MINUTE < notice.published <= at or at in (
                    notice.deadline - 5 * MINUTE,
                    notice.deadline,
                ):
                    self.book.delist(
                        notice.symbol,
                        urgent=at >= notice.deadline - 5 * MINUTE,
                        suspended=at >= notice.deadline,
                    )
                    self.events.append(
                        {"时间": at, "下架处置": notice.symbol, "截止": notice.deadline}
                    )
            self.mark_and_fund(at)
            if at % FIVE == 0:
                old = self.book.breaker.level
                level = self.tape.levels[at]
                self.book.monitor(at, level)
                if level is None:
                    self.shortfalls.add("熔断监测缺口")
                if self.book.breaker.level != old or level is None:
                    self.events.append(
                        {"时间": at, "前级": old, "监测": level, "当前": self.book.breaker.level}
                    )
            if at % HOUR == 0:
                self.on_hour(at)
            self.check_limits(at)
            if self.book.exits:
                self.exit_orders(at, {})
            if at % HOUR == self.cfg.delay * MINUTE:
                self.entries(at)
            self.inside(at)
            self.measure(at + MINUTE)
        opening = [o for o in self.orders if not o["只减仓"]]
        filled = [o for o in opening if o["成交"]]
        summary = {
            "组别": self.cfg.group,
            "起点": start,
            "终点": end,
            "净收益率": self.equity() / START_CASH - 1,
            "最大回撤": self.drawdown,
            "回撤起点": self.draw_start or None,
            "修复毫秒": self.recovery,
            "总候选": self.total_candidates,
            "未下单": self.ignored,
            "开加仓委托": len(opening),
            "成交笔数": len(filled),
            "部分成交笔数": sum(o["成交"] < o["委托"] for o in filled),
            "成交率": D(len(filled)) / len(opening) if opening else None,
            "最大持仓数": self.max_names,
            "期末余仓": len(self.book.positions),
            "换手名义": self.turnover,
            "手续费": self.fees,
            "资金费净支出": self.accrued,
            "冲击": self.impact,
            "超限轮数": self.cap_hits,
            "单币或组合超限拦截": sum("超限" in s["结果"] for s in self.signals),
            "信号价偏差均值": sum(
                (o["价格"] / o["信号价"] - 1) * (1 if o["方向"] == "LONG" else -1) for o in filled
            )
            / len(filled)
            if filled
            else None,
            "保护空窗毫秒": None,
            "强平事件": None,
            "最大超限": self.max_excess,
            "超限分钟": self.excess_minutes,
            "额外减仓成本": self.extra_cost,
            "额外减仓笔数": self.extra_count,
            "正常预算峰值": self.max_normal,
            "兜底预算峰值": self.max_backup,
            "三级锁定": self.book.breaker.level == 3,
            "数据不足": sorted(self.shortfalls),
            "计划拒绝": dict(Counter(r["结果"] for r in self.signals if r["结果"] != "已产生意图")),
        }
        return Result(summary, self.orders, self.signals, self.curve, self.events)
