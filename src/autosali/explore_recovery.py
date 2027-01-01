"""隔离演练只读补查。不能重发写操作，失败只保留原在途记录。"""

from decimal import Decimal

from .demo_portfolio import scoped, validate
from .demo_session_orders import QUOTE_MS, reconcile, restore
from .demo_session_receipts import ReceiptCheck, receipt
from .updates.payload import require


def read_evidence(read, *, clock, wait, deadline, urgent, backup=None):
    """在同一来源内补读。等待由演练时钟推进，遇到退出请求立即让路。"""
    for delay in (0, 100, 250):
        if urgent() or clock() + delay >= deadline:
            break
        if delay:
            wait(delay)
        if urgent() or clock() >= deadline:
            break
        try:
            data = (backup if delay == 250 and backup is not None else read)()
        except ReceiptCheck as exc:
            if not exc.retry:
                raise
        except (TimeoutError, ConnectionError):
            continue
        else:
            if clock() < deadline and not urgent():
                return data
            break
    return None


def recover(pending, lookup, *, other, face, limit, clock, wait, deadline, urgent):
    """只核对原编号。返回终态和原始事件，交给账本原子持久化后才允许后续新信号。"""
    order = restore(pending)
    require(not order.reduce_only and order.symbol not in other and order.ioc)

    def check():
        detail, fills, account = lookup(order.symbol, order.client_id)
        now = clock()
        require(0 <= now - account.read_at_ms < QUOTE_MS)
        result = receipt(order, detail, fills, now, Decimal(pending["accFillSz"]))
        sub = scoped(account, order.symbol)
        remaining, holding, events = reconcile(pending, result, sub, None, "okx_demo")
        if remaining is not None:
            return None
        book = other.copy()
        if holding:
            pos = sub.positions[order.symbol]
            require(
                pos.average == sum(t.price * t.quantity for t in result.trades) / result.cumulative
            )
            holding["average"] = str(pos.average)
            book[order.symbol] = {"holding": holding, "reserve": pending["reserve"], "face": face}
        validate(account, book, now, limit=limit)
        return book, events

    return read_evidence(check, clock=clock, wait=wait, deadline=deadline, urgent=urgent)


def quotes(names, primary, alternate, *, clock, wait, deadline, urgent):
    """先扫所有标的，失败后再批量退避，个别断线不占用其他标的的首读时间。"""
    ready = {}
    names = set(names)
    missing = names.copy()
    for delay, read in ((0, primary), (100, primary), (250, alternate)):
        if not missing or urgent() or clock() + delay >= deadline:
            break
        if delay:
            wait(delay)
        for name in sorted(missing):
            if urgent() or clock() >= deadline:
                return {}, set(names)
            try:
                tape, q = read(name)
                if tape.symbol == q.symbol == name and 0 <= clock() - q.at_ms < QUOTE_MS:
                    ready[name] = tape, q
                    missing.remove(name)
            except (TimeoutError, ConnectionError, KeyError, ValueError, TypeError, AttributeError):
                continue
    if urgent() or clock() >= deadline:
        return {}, set(names)
    ready = {k: v for k, v in ready.items() if 0 <= clock() - v[1].at_ms < QUOTE_MS}
    return ready, set(names) - ready.keys()
