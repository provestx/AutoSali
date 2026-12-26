"""本机控制演练。只有模拟注入，不请求交易所。"""

from decimal import Decimal as D

from autosali.ledger.book import Book
from autosali.ledger.types import Entry, Fill, Protection, Reason
from autosali.market import FIVE, HOUR
from autosali.models import Instrument, Side
from autosali.okx.wire import Rejected
from autosali.risk.portfolio import StudyLimits, Terms

SCOPE = "offline-management"
DEMO_SYMBOL = "CASE-USDT-SWAP"


def initial() -> Book:
    return Book(SCOPE, StudyLimits("B", D(".2"), D(".01"), 2, 2000), reconciled=True)


def scenario(book: Book, action: str, at: int):
    if action == "exercise":
        if book.occupied() or book.breaker.level:
            raise Rejected("已有未完成的演练，请先核实")
        t = at // HOUR * HOUR
        if t <= book.signals.get(DEMO_SYMBOL, -1):
            raise Rejected("本小时演练已使用该信号，不重复开仓")
        book.pool = {DEMO_SYMBOL}
        book.monitor(t, 0)
        instrument = Instrument(DEMO_SYMBOL, D(".1"), D(1), D(1), D(".1"), D(10), 1)
        terms = Terms(D(10000), D(10000), D(100), D(0), D(0), D(1), {1: D(0)})
        order = book.reserve(
            Entry(instrument, Side.LONG, book.version, t, D(100), D(100), D(98), D(95), terms), t
        )
        book.fill(Fill(order.client_id, order.client_id, D(60), D(100), D(0), t))
        book.reconcile_order(
            order.client_id, cumulative=D(60), actual=D(60), terminal=True, no_orders=True, at=t
        )
        proof = Protection(
            DEMO_SYMBOL, Side.SHORT, D(95), D(60), "mark", True, True, True, "offline", t
        )
        if not book.verify(
            DEMO_SYMBOL, proof, t, liquidation=D(0), dynamic_buffer=D(1), mark=D(100)
        ):
            raise Rejected("演练保护初始化失败")
    elif action == "emergency":
        if not book.positions:
            raise Rejected("演练账本当前无仓位")
        for symbol in book.positions:
            book.request_exit(symbol, D(0), Reason.EMERGENCY)
        if not book.dispatch(at, {}):
            raise Rejected("有未解决委托，请核实后重试")
    elif action == "settle":
        active = [o for o in book.orders.values() if o.pending and o.reduce_only]
        if not active:
            raise Rejected("没有可核实的演练退出意图")
        for o in active:
            book.fill(Fill(o.client_id, o.client_id, o.quantity, D(100), D(0), at))
            if not book.reconcile_order(
                o.client_id,
                cumulative=o.quantity,
                actual=D(0),
                terminal=True,
                no_orders=True,
                at=at,
            ):
                raise Rejected("演练余仓核对失败")
    elif action == "lock":
        if book.occupied() or book.breaker.level:
            raise Rejected("须先核实无演练余仓与挂单")
        t = at // FIVE * FIVE
        # 用已完成的离线时间线开一个独立恢复演练，不能覆盖已有轮次。
        if book.breaker.last_ms >= t - 6 * HOUR:
            raise Rejected("当前账本已有较新监测记录，不回拨时钟")
        book.monitor(t - 6 * HOUR, 3)
        book.monitor(t, 0)
    elif action == "recover":
        book.monitor(at // FIVE * FIVE, 0)
        book.recover(
            at,
            flat_at_exchange=not book.positions,
            no_orders=not book.occupied(),
            reviewed=True,
            confirmed=True,
        )
    else:
        raise Rejected("不支持的离线动作")
