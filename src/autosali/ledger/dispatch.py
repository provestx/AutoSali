"""发单边界的持久化状态机。只产出离线报文，交易所写入通道没有接入。"""

from decimal import Decimal

from psycopg.pq import TransactionStatus

from autosali.market import FIVE, HOUR
from autosali.okx.contracts import order_shape, order_update
from autosali.okx.wire import Rejected
from autosali.ops import Lease
from autosali.risk.portfolio import Denied

from .repository import Journal
from .types import Status


class Dispatch:
    """报文只能在独占会话提交记账后取出一次。中断后必须查询，不允许重新取出。"""

    def __init__(self, lease: Lease):
        self.lease = lease
        self.journal = Journal(lease.conn)

    def _apply(self, event, label, at, operation):
        conn = self.lease.conn
        if not conn.autocommit or conn.info.transaction_status != TransactionStatus.IDLE:
            raise Rejected("发单记录必须独立提交")

        def fenced(book):
            self.lease.heartbeat()
            operation(book)

        return self.journal.apply(self.lease.scope, event, label, at, fenced)

    def claim(self, key: str, at: int) -> dict | None:
        body = {}

        def take(book):
            order = book.orders.get(key)
            if not order or order.client_id != key or not book.connected or at < order.created_ms:
                raise Denied("委托不存在、时钟倒退或连接中断")
            symbol = order.symbol
            if symbol in book.suspended or order.filled or order.exchange_id:
                raise Denied("委托已有结果或合约停牌")
            if order.reduce_only:
                position = book.positions.get(symbol)
                plan = book.exits.get(symbol)
                if (
                    not position
                    or not plan
                    or not position.checked
                    or plan.blocked
                    or position.version != order.version
                    or position.side != -order.side
                    or order.quantity > position.quantity - plan.target
                    or any(o.client_id != key for o in book.active(symbol))
                ):
                    raise Denied("只减仓方向、目标或剩余仓位不符")
            else:
                signal = order.signal
                if (
                    not signal
                    or not book.reconciled
                    or book.breaker.level
                    or not book.breaker.data_ok
                    or not 0 <= at - book.breaker.last_ms < FIVE
                    or not 0 <= at - signal.close_ms < HOUR
                    or signal.close_ms <= book.entry_after
                    or book.signals.get(symbol) != signal.close_ms
                    or book.version != order.version
                    or symbol not in book.pool
                    or symbol in book.delisted
                    or symbol in book.local_faults
                    or book.exits
                    or symbol in book.positions
                    or any(not book.protected(p) for p in book.positions.values())
                    or any(
                        o.status == Status.UNKNOWN or o.cancel_required
                        for o in book.orders.values()
                        if o.pending
                    )
                ):
                    raise Denied("预占后的状态变化，禁止发出新增委托")
            body.update(order_shape(order))
            # 故障可能发生在事务提交和网络调用之间，此时也不能推断未发出。
            order.status = Status.UNKNOWN

        if not self._apply("claim/" + key, "取出一次，结果待核对", at, take):
            return None
        return body

    def reconcile(self, key: str, rows: list[dict], *, actual: Decimal, no_orders: bool, at: int):
        """合并本单成交、终态、独立净仓及挂单核对结果。矛盾时回滚，保留未知状态。"""

        def reconcile_order(book):
            order = book.orders.get(key)
            if not order or order.status != Status.UNKNOWN or not rows or no_orders is not True:
                raise Denied("未取得可结案的委托、成交和挂单证据")
            terminal = None
            for row in rows:
                update = order_update(row, order)
                if terminal is not None and terminal != row:
                    raise Denied("委托终态后又收到不一致的回报")
                if update.terminal:
                    terminal = row
                book.receipt(key, update.exchange_id)
                if update.fill:
                    if update.fill.at_ms > at:
                        raise Denied("成交时间晚于核对时刻")
                    book.fill(update.fill)
                if update.cumulative != order.filled:
                    raise Denied("成交明细与累计数量不符")
            if not update.terminal or not book.reconcile_order(
                key,
                cumulative=update.cumulative,
                actual=actual,
                terminal=True,
                no_orders=True,
                at=at,
            ):
                raise Denied("仍有余单或净仓证据不符")

        return self._apply("terminal/" + key, "核对成交、委托和实仓", at, reconcile_order)
