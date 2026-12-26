"""账户维度的离线状态机。调用方在同一数据库事务中检查、变更并持久化。"""

from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from uuid import NAMESPACE_URL, uuid5

from autosali.market import FIVE, HOUR
from autosali.models import Side
from autosali.okx.wire import check_symbol
from autosali.risk import Breaker, add_limit, advance_stops, break_even, covered, floor_lot
from autosali.risk.portfolio import Denied, Exposure, StudyLimits, allocate, fits
from autosali.risk.sizing import ZERO, _numbers

from .types import Entry, Exit, Fill, Order, Position, Protection, Reason, Status


@dataclass
class Book:
    account: str
    limits: StudyLimits
    version: int = 1
    versions: list[str] = field(default_factory=lambda: ["离线基线"])
    pool: set[str] = field(default_factory=set)
    positions: dict[str, Position] = field(default_factory=dict)
    orders: dict[str, Order] = field(default_factory=dict)
    trades: dict[str, Fill] = field(default_factory=dict)
    exits: dict[str, Exit] = field(default_factory=dict)
    signals: dict[str, int] = field(default_factory=dict)
    local_faults: set[str] = field(default_factory=set)
    delisted: set[str] = field(default_factory=set)
    suspended: set[str] = field(default_factory=set)
    urgent_delist: set[str] = field(default_factory=set)
    connected: bool = True
    breaker: Breaker = field(default_factory=Breaker)
    reconciled: bool = False
    entry_after: int = -1
    alerts: list[str] = field(default_factory=list)

    def __post_init__(self):
        if not self.account.startswith("offline-") or not self.account.isascii():
            raise Denied("仅支持离线账本")
        if len(self.pool) > 30 or self.version != len(self.versions):
            raise Denied("版本或名单无效")

    def publish(self, label: str, *, confirmed: bool, rollback: int | None = None):
        if (
            confirmed is not True
            or not label
            or (rollback is not None and not 1 <= rollback <= self.version)
        ):
            raise Denied("未确认研究版本或回滚目标不存在")
        self.versions.append(label if rollback is None else self.versions[rollback - 1])
        self.version = len(self.versions)
        for order in self.orders.values():
            if order.pending and not order.reduce_only:
                order.cancel_required = True
        return self.version

    def fault(self, at: int, symbol: str | None = None, *, isolated=False):
        if symbol is not None and symbol != "BTC-USDT-SWAP" and isolated is True:
            self.local_faults.add(check_symbol(symbol))
            self.alerts.append(f"{symbol} 局部数据异常")
        else:
            self.reconciled = False
            self.entry_after = max(self.entry_after, at)
            self.alerts.append("全局核查未通过，暂停新增风险")

    def restore(
        self, at: int, *, account_ok: bool, orders_ok: bool, market_ok: bool, protections_ok: bool
    ):
        self.entry_after = max(self.entry_after, at)
        self.connected = account_ok is True and orders_ok is True
        self.reconciled = (
            all(x is True for x in (account_ok, orders_ok, market_ok, protections_ok))
            and not any(o.status == Status.UNKNOWN for o in self.orders.values())
            and all(self.protected(p) for p in self.positions.values())
        )
        if not self.reconciled:
            self.alerts.append("恢复核对未完成")
        return self.reconciled

    def active(self, symbol: str) -> list[Order]:
        return [o for o in self.orders.values() if o.symbol == symbol and o.pending]

    def occupied(self) -> set[str]:
        return set(self.positions) | {
            o.symbol for o in self.orders.values() if o.pending and not o.reduce_only
        }

    @staticmethod
    def protected(p: Position) -> bool:
        evidence = p.protection
        return (
            p.quantity > 0
            and p.checked
            and p.safety_checked
            and evidence is not None
            and evidence.active
            and evidence.reduce_only
            and evidence.market
            and evidence.trigger_type == "mark"
            and evidence.symbol == p.instrument.symbol
            and evidence.direction == -p.side
            and evidence.quantity == p.quantity
            and evidence.trigger == p.backup
            and not evidence.close_fraction
            and p.unprotected_since is None
            and evidence.at_ms >= p.changed_ms
        )

    def _id(self, symbol: str, version: int, at: int, action: str) -> str:
        # 已冻结的离线编号命名空间，重放及升级后不得产生第二个意图编号。
        name = f"autookx/offline/{self.account}/{version}/{symbol}/{at}/{action}/{len(self.orders)}"
        return uuid5(NAMESPACE_URL, name).hex

    def _gate(self, entry: Entry, at: int):
        symbol = check_symbol(entry.instrument.symbol)
        if (
            entry.version != self.version
            or type(entry.version) is not int
            or entry.close_ms % HOUR
            or not 0 <= at - entry.close_ms < HOUR
            or entry.close_ms <= max(self.entry_after, self.signals.get(symbol, -1))
        ):
            raise Denied("版本不符、重复或过期信号")
        if (
            not self.connected
            or not self.reconciled
            or self.breaker.level
            or not self.breaker.data_ok
            or not 0 <= at - self.breaker.last_ms < FIVE
            or self.exits
            or self.active(symbol)
            or any(
                o.status == Status.UNKNOWN or o.cancel_required
                for o in self.orders.values()
                if o.pending
            )
            or any(not self.protected(p) for p in self.positions.values())
            or symbol in self.delisted
            or symbol in self.local_faults
        ):
            raise Denied("熔断、保护、行情或订单状态尚未通过")
        if symbol not in self.positions and (len(self.occupied()) >= 5 or symbol not in self.pool):
            raise Denied("持仓名额不足或不在当期币池")

    def _add_quantity(self, pos: Position, entry: Entry) -> Decimal:
        if (
            entry.side != pos.side
            or pos.version != self.version
            or entry.instrument != pos.instrument
            or pos.stage not in ("breakeven", "trailing")
            or not entry.strong
            or pos.side * (entry.terms.mark - pos.average) <= 0
            or entry.normal != pos.normal
            or entry.backup != pos.backup
            or not self.protected(pos)
        ):
            raise Denied("旧版、趋势、浮盈或双重保护不符合加仓条件")
        maximum = add_limit(
            pos.first, pos.added, pos.adds, self.limits.max_adds, pos.instrument.lot
        )
        return min(entry.requested, maximum)

    def reserve(self, entry: Entry, at: int) -> Order:
        self._gate(entry, at)
        s = entry.instrument.symbol
        pos = self.positions.get(s)
        requested = self._add_quantity(pos, entry) if pos else entry.requested
        own = pos.risk() if pos else Exposure()
        if pos:
            own = Exposure(
                own.normal,
                own.backup,
                pos.quantity * pos.instrument.contract_value * entry.terms.mark,
                own.margin,
            )
        usages = {name: existing.risk() for name, existing in self.positions.items() if name != s}
        margin = ZERO
        for outstanding in self.orders.values():
            if not outstanding.pending or outstanding.reduce_only:
                continue
            pending = outstanding.remainder_risk()
            name = outstanding.symbol
            usages[name] = usages.get(name, Exposure()) + pending
            margin += pending.margin
        if any(not fits(self.limits, entry.terms.equity, u, u) for u in usages.values()):
            raise Denied("已有仓位或在途订单的单币风险超限")
        other = sum(usages.values(), Exposure())
        allocation = allocate(
            entry.instrument,
            entry.side,
            entry.limit,
            entry.normal,
            entry.backup,
            entry.terms,
            self.limits,
            other,
            own,
            margin,
            requested,
            adding=pos is not None,
        )
        if pos:
            q = allocation.quantity
            total = q + pos.quantity
            average = (q * entry.limit + pos.average * pos.quantity) / total
            costs = (
                pos.paid_costs
                + q * entry.limit * pos.instrument.contract_value * entry.terms.fee_rate
            )
            be = break_even(
                pos.instrument,
                pos.side,
                average,
                total,
                costs,
                max(entry.terms.fee_rate, pos.fee_rate),
                max(entry.terms.slippage, pos.slippage),
            )
            if not covered(pos.side, pos.normal, pos.backup, be):
                raise Denied("加仓后两道止损未分别覆盖整仓成本")
            if allocation.leverage != pos.leverage:
                raise Denied("合并持仓杠杆变化须另行核对")
        action = "add" if pos else "open"
        key = self._id(s, entry.version, entry.close_ms, action)
        order = Order(
            key,
            s,
            entry.side,
            entry.version,
            allocation.quantity,
            at,
            False,
            True,
            entry.limit,
            entry,
            pos is not None,
            allocation.exposure,
            allocation.leverage,
        )
        self.orders[key] = order
        self.signals[s] = entry.close_ms
        return order

    def receipt(self, key: str, exchange_id: str | None):
        order = self.orders[key]
        if not order.pending:
            return
        if not exchange_id:
            order.status = Status.UNKNOWN
            self.alerts.append(f"{order.symbol} 回执未知，查询委托、成交与实仓")
        else:
            if (order.exchange_id and order.exchange_id != exchange_id) or any(
                o.client_id != key and o.exchange_id == exchange_id for o in self.orders.values()
            ):
                raise Denied("交易所订单号冲突")
            order.exchange_id = exchange_id
            if order.status == Status.RESERVED:
                order.status = Status.ACCEPTED

    def fill(self, event: Fill) -> bool:
        o = self.orders[event.client_id]
        key = o.symbol + "/" + event.trade_id
        if key in self.trades:
            if self.trades[key] != event:
                raise Denied("成交编号存在冲突")
            return False
        _numbers(event.quantity, event.price, event.fee)
        if (
            not event.trade_id
            or not o.pending
            or event.at_ms < o.created_ms
            or min(event.quantity, event.price) <= 0
            or o.filled + event.quantity > o.quantity
        ):
            raise Denied("成交数量、时间或状态无效")
        pos = self.positions.get(o.symbol)
        if o.reduce_only:
            if (
                not pos
                or pos.side == o.side
                or event.quantity > pos.quantity
                or event.quantity % pos.instrument.lot
            ):
                raise Denied("只减仓成交会导致反向开仓或数量错配")
            pos.paid_costs *= 1 - event.quantity / pos.quantity
            pos.quantity -= event.quantity
        else:
            signal = o.signal
            if not signal or event.quantity % signal.instrument.lot:
                raise Denied("新增成交缺少信号或数量异常")
            if pos is None:
                if o.adding or o.filled:
                    raise Denied("无法归属成交")
                pos = Position(
                    signal.instrument,
                    o.version,
                    o.side,
                    ZERO,
                    ZERO,
                    ZERO,
                    signal.normal,
                    signal.backup,
                    ZERO,
                    signal.terms.fee_rate,
                    signal.terms.slippage,
                    signal.terms.mark,
                    o.leverage,
                )
                self.positions[o.symbol] = pos
            if pos.side != o.side or pos.version != o.version:
                raise Denied("成交方向或版本冲突")
            if o.adding:
                pos.added += event.quantity
                pos.adds += int(o.filled == 0)
                pos.fee_rate = max(pos.fee_rate, signal.terms.fee_rate)
                pos.slippage = max(pos.slippage, signal.terms.slippage)
            else:
                pos.first += event.quantity
            total = pos.quantity + event.quantity
            pos.average = (pos.quantity * pos.average + event.price * event.quantity) / total
            pos.quantity = total
            pos.paid_costs += event.fee
        pos.invalidate(event.at_ms)
        if o.price is not None and o.side * (event.price - o.price) > 0:
            self.fault(event.at_ms)
            self.alerts.append(f"{o.symbol} 成交越过限价，需复核")
        o.filled += event.quantity
        if o.status != Status.UNKNOWN:
            o.status = Status.PARTIAL
        self.trades[key] = event
        if o.symbol in self.delisted and pos.quantity > 0:
            self.request_exit(
                o.symbol, ZERO, Reason.EXPIRED if o.symbol in self.urgent_delist else Reason.DELIST
            )
            self.exits[o.symbol].blocked = o.symbol in self.suspended
        if (
            self.breaker.level == 2
            and pos.quantity > 0
            and not o.reduce_only
            and o.symbol not in self.exits
        ):
            self.request_exit(
                o.symbol, floor_lot(pos.quantity / 2, pos.instrument.lot), Reason.HALF
            )
        if self.breaker.level == 3 and pos.quantity > 0:
            self.request_exit(o.symbol, ZERO, Reason.FLAT)
        return True

    def reconcile_order(
        self,
        key: str,
        *,
        cumulative: Decimal,
        actual: Decimal,
        terminal: bool,
        no_orders: bool,
        at: int,
    ) -> bool:
        """actual 是带方向的实际净持仓。结案和合约解锁必须有独立的持仓及挂单证据。"""
        order = self.orders[key]
        p = self.positions.get(order.symbol)
        expected = p.quantity * p.side if p else ZERO
        if not order.pending:
            return False
        if (
            not isinstance(actual, Decimal)
            or not actual.is_finite()
            or at < order.created_ms
            or (p and at < p.changed_ms)
            or actual != expected
            or cumulative != order.filled
        ):
            self.fault(at)
            order.status = Status.UNKNOWN
            return False
        if p:
            p.checked = True
        if terminal is not True:
            return False
        order.status = Status.TERMINAL
        order.cancel_required = False
        if p and p.quantity == 0:
            self.release(order.symbol, no_orders=no_orders)
        elif p and order.symbol in self.exits and self.exits[order.symbol].target >= p.quantity:
            self.exits.pop(order.symbol)
        return True

    def release(self, symbol: str, *, no_orders: bool) -> bool:
        p = self.positions.get(symbol)
        if not p or not p.checked or p.quantity or self.active(symbol) or no_orders is not True:
            return False
        del self.positions[symbol]
        self.exits.pop(symbol, None)
        return True

    def verify(
        self,
        symbol: str,
        proof: Protection | None,
        at: int,
        *,
        liquidation: Decimal | None,
        dynamic_buffer: Decimal | None,
        mark: Decimal,
    ) -> bool:
        p = self.positions[symbol]
        _numbers(mark)
        if mark <= 0 or at < p.changed_ms:
            raise Denied("持仓核实的标记价或时间异常")
        p.mark = mark
        p.safety_checked = (
            isinstance(liquidation, Decimal)
            and liquidation.is_finite()
            and liquidation >= 0
            and isinstance(dynamic_buffer, Decimal)
            and dynamic_buffer.is_finite()
            and dynamic_buffer >= 0
            and p.side * (p.backup - liquidation)
            >= max(mark * self.limits.floor_rate, dynamic_buffer)
        )
        if (
            proof
            and proof.algo_id
            and proof.at_ms <= at
            and proof.at_ms
            >= max(p.changed_ms, p.unprotected_since if p.unprotected_since is not None else 0)
            and proof.symbol == symbol
            and proof.direction == -p.side
            and proof.trigger == p.backup
            and proof.quantity == p.quantity
            and proof.active is True
            and proof.reduce_only is True
            and proof.market is True
            and proof.trigger_type == "mark"
            and not proof.close_fraction
        ):
            p.protection = proof
            p.unprotected_since = None
            p.retried = False
        else:
            p.protection = None
            if p.unprotected_since is None:
                p.unprotected_since = at
        if not p.safety_checked:
            self.alerts.append(f"{symbol} 强平间距待核实，冻结新增")
        if p.quantity and p.side * (mark - p.normal) <= 0:
            self.request_exit(
                symbol,
                ZERO,
                Reason.STOP
                if p.side * (mark - p.backup) <= 0 or p.stage == "initial"
                else Reason.TRAIL,
            )
            return False
        return self.protected(p)

    def request_exit(self, symbol: str, target: Decimal, reason: Reason):
        p = self.positions[symbol]
        _numbers(target)
        if target > p.quantity or target % p.instrument.lot or (reason.priority == 0 and target):
            raise Denied("无效目标余仓")
        if target == p.quantity:
            return
        old = self.exits.get(symbol)
        urgent = old is None or reason.priority < old.reason.priority
        if not old:
            self.exits[symbol] = Exit(target, reason)
        else:
            old.target = min(old.target, target)
            if urgent:
                old.reason = reason
        for order in self.active(symbol):
            if not order.reduce_only or (urgent and order.ioc):
                order.cancel_required = True

    def dispatch(self, at: int, prices: dict[str, Decimal]) -> list[Order]:
        """生成离线只减仓意图。未知委托不能重发，普通退出 IOC 只走一次。"""
        if not self.connected:
            return []
        actions = []
        for symbol, plan in sorted(self.exits.items(), key=lambda e: (e[1].reason.priority, e[0])):
            p = self.positions[symbol]
            if (
                self.active(symbol)
                or plan.blocked
                or not p.checked
                or at < p.changed_ms
                or p.quantity <= plan.target
            ):
                continue
            amount = p.quantity - plan.target
            if amount < p.instrument.minimum or amount % p.instrument.lot:
                self.alerts.append(f"{symbol} 尾仓未核实最小量规则")
                continue
            ioc = plan.reason.priority == 2 and not plan.ioc_used
            price = prices.get(symbol) if ioc else None
            if ioc and (
                not isinstance(price, Decimal)
                or not price.is_finite()
                or price <= 0
                or price % p.instrument.tick
            ):
                self.alerts.append(f"{symbol} 缺少有效 IOC 退出价格")
                continue
            key = self._id(symbol, p.version, at, "exit")
            order = Order(key, symbol, Side(-p.side), p.version, amount, at, True, ioc, price)
            self.orders[key] = order
            plan.ioc_used |= ioc
            actions.append(order)
        return actions

    def monitor(self, at: int, level: int | None):
        triggered = self.breaker.observe(at, level)
        if level is None and at == self.breaker.last_ms:
            self.fault(at)
        if self.breaker.level > 0:
            for order in self.orders.values():
                if order.pending and not order.reduce_only:
                    order.cancel_required = True
        if triggered:
            for symbol, p in self.positions.items():
                if level == 3:
                    self.request_exit(symbol, ZERO, Reason.FLAT)
                else:
                    target = floor_lot(p.quantity / 2, p.instrument.lot)
                    self.request_exit(symbol, target, Reason.HALF)
        return triggered

    def recover(
        self, at: int, *, flat_at_exchange: bool, no_orders: bool, reviewed: bool, confirmed: bool
    ):
        flat = (
            flat_at_exchange is True
            and no_orders is True
            and not self.positions
            and not self.exits
            and not any(o.pending for o in self.orders.values())
            and self.reconciled
        )
        self.breaker.recover(at, reconciled_flat=flat, reviewed=reviewed, confirmed=confirmed)
        self.entry_after = max(self.entry_after, at)

    def protection_action(
        self,
        symbol: str,
        at: int,
        *,
        retryable_rejection: bool = False,
        danger: bool = False,
        online: bool = True,
    ) -> str:
        p = self.positions[symbol]
        if not p.quantity or p.unprotected_since is None:
            return "无需补挂"
        if at < p.unprotected_since:
            raise Denied("保护时间倒退")
        timeout = at - p.unprotected_since >= self.limits.protection_ms
        if not online:
            self.connected = False
            self.fault(at)
            self.alerts.append(f"{symbol} 失联，保护未解决")
        if danger or timeout:
            self.alerts.append(f"{symbol} 保护失效，须核实余仓并退出")
            self.request_exit(symbol, ZERO, Reason.UNPROTECTED)
            return "只减仓退出" if online and p.checked else "等待实仓核实"
        if (
            retryable_rejection
            and online
            and not p.retried
            and p.checked
            and symbol not in self.exits
        ):
            p.retried = True
            return "补挂一次"
        return "先查有效保护"

    def delist(self, symbol: str, *, urgent: bool = False, suspended: bool = False):
        self.delisted.add(check_symbol(symbol))
        self.pool.discard(symbol)
        if urgent:
            self.urgent_delist.add(symbol)
        if suspended:
            self.suspended.add(symbol)
        else:
            self.suspended.discard(symbol)
        for order in self.active(symbol):
            if not order.reduce_only:
                order.cancel_required = True
        if symbol in self.positions and self.positions[symbol].quantity:
            self.request_exit(
                symbol, ZERO, Reason.EXPIRED if symbol in self.urgent_delist else Reason.DELIST
            )
            self.exits[symbol].blocked = suspended
        if suspended:
            self.alerts.append(f"{symbol} 停牌，等待最终持仓与结算")

    def signal_on_position(
        self, symbol: str, version: int, side: Side, close_ms: int, *, weak=False
    ):
        p = self.positions[symbol]
        if p.version != version or close_ms <= self.signals.get(symbol, -1):
            return
        if p.side != side or (weak and symbol not in self.pool):
            self.signals[symbol] = close_ms
            self.request_exit(symbol, ZERO, Reason.REVERSAL if p.side != side else Reason.OFF_POOL)

    def restore_symbol(self, symbol: str, at: int):
        self.signals[symbol] = max(at, self.signals.get(symbol, -1))
        self.local_faults.discard(symbol)

    def trail(
        self,
        symbol: str,
        at: int,
        mark: Decimal,
        atr: Decimal,
        *,
        be_r: Decimal,
        trail_r: Decimal,
        normal_multiple: Decimal,
        backup_multiple: Decimal,
    ) -> bool:
        """用已知最有利标记价收紧目标。保护改单的核实独立进行。"""
        p = self.positions[symbol]
        if p.quantity <= 0 or at < p.changed_ms or not p.checked:
            raise Denied("持仓或跟踪时点不符")
        _numbers(mark, atr)
        if not min(mark, atr):
            raise Denied("标记价或波幅异常")
        if p.side * (mark - p.normal) <= 0:
            reason = (
                Reason.STOP
                if p.side * (mark - p.backup) <= 0 or p.stage == "initial"
                else Reason.TRAIL
            )
            self.request_exit(symbol, ZERO, reason)
            return False
        if p.reference is None:
            p.reference = p.average
            p.initial_r = p.side * (p.reference - p.normal)
        p.mark = mark
        better = max if p.side == Side.LONG else min
        p.peak = better(mark, p.peak or p.reference)
        normal, backup, stage = advance_stops(
            p.side,
            p.reference,
            p.initial_r,
            p.peak,
            atr,
            p.normal,
            p.backup,
            p.breakeven(),
            be_r,
            trail_r,
            normal_multiple,
            backup_multiple,
        )
        mode = ROUND_CEILING if p.side == Side.LONG else ROUND_FLOOR
        tick = p.instrument.tick
        old = p.backup
        p.normal, p.backup = [
            (price / tick).to_integral_value(rounding=mode) * tick for price in (normal, backup)
        ]
        p.stage = stage
        if p.backup != old:
            p.protection = None
            p.changed_ms = at
            if p.unprotected_since is None:
                p.unprotected_since = at
        if p.side * (mark - p.normal) <= 0:
            self.request_exit(symbol, ZERO, Reason.TRAIL)
        return p.backup != old
