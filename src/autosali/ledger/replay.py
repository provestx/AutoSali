"""确定性故障脚本。所有数量、编号和时间均为离线注入，绝不连接交易所。"""

from decimal import Decimal as D

from autosali.market import FIVE, HOUR
from autosali.models import Instrument, Side
from autosali.risk import level_for
from autosali.risk.portfolio import Denied, StudyLimits, Terms

from .book import Book
from .repository import data, load
from .types import Entry, Fill, Protection

SYMBOL = "CASE-USDT-SWAP"


def replay(side: Side) -> list[dict]:
    book = Book(
        "offline-replay",
        StudyLimits("B", D(".2"), D(".01"), 2, 2000),
        pool={SYMBOL},
        reconciled=True,
    )
    product = Instrument(SYMBOL, D(".1"), D(1), D(1), D(".1"), D(100), 1)
    liq = D(0 if side == Side.LONG else 200)
    terms = Terms(D(10000), D(10000), D(100), D(0), D(0), D(1), {1: liq})
    entry = Entry(
        product, side, 1, HOUR, D(100), D(100), D(100 - 2 * side), D(100 - 5 * side), terms
    )
    timeline = []

    def record(at: int, note: str, expected: int, order=None):
        p = book.positions.get(SYMBOL)
        actual = int(p.quantity) if p else 0
        if actual != expected:
            raise Denied("故障回放持仓不符合预期")
        timeline.append(
            {
                "相对毫秒": at - HOUR,
                "事件": note,
                "预期余仓": expected,
                "账本余仓": actual,
                "意图编号": order.client_id if order else None,
                "目标张数": str(order.quantity) if order else None,
                "仅减仓": order.reduce_only if order else None,
                "保护核实": book.protected(p) if p else None,
                "保护单": p.protection.algo_id if p and p.protection else None,
                "熔断": book.breaker.level,
                "预占名额": len(book.occupied()),
            }
        )

    def settle(order, at, qty, actual, protect=True):
        fill = Fill("T" + str(len(book.trades) + 1), order.client_id, D(qty), D(100), D(0), at)
        book.fill(fill)
        if book.fill(fill):
            raise Denied("重复成交入账")
        if not book.reconcile_order(
            order.client_id,
            cumulative=D(qty),
            actual=D(side * actual),
            terminal=True,
            no_orders=True,
            at=at,
        ):
            raise Denied("仓位对账失败")
        if protect and actual:
            proof = Protection(
                SYMBOL,
                Side(-side),
                entry.backup,
                D(actual),
                "mark",
                True,
                True,
                True,
                "P" + str(len(book.trades)),
                at,
            )
            if not book.verify(
                SYMBOL, proof, at, liquidation=liq, dynamic_buffer=D(1), mark=D(100)
            ):
                raise Denied("保护数量或方向错配")

    book.monitor(HOUR, 0)
    opening = book.reserve(entry, HOUR)
    book.receipt(opening.client_id, None)
    record(HOUR, "发出一次 IOC 意图后丢失回执，预占全部风险", 0, opening)
    settle(opening, HOUR + 100, 60, 60)
    try:
        book.reserve(entry, HOUR + 120)
    except Denied:
        record(HOUR + 120, "实际成交 60 张，重复推送与同信号均未补单", 60, opening)
    else:
        raise Denied("重复信号绕过锁定")
    book.publish("候选二", confirmed=True)
    book.publish("回滚", confirmed=True, rollback=1)
    book = load(data(book), book.account)
    if book.positions[SYMBOL].version != 1 or book.version != 3:
        raise Denied("回滚改变了持仓版本")
    record(HOUR + 150, "换版回滚并重建账本，原版持仓仍锁定", 60)
    at = HOUR + FIVE
    book.monitor(at, level_for(3, -3))
    (half,) = book.dispatch(at, {})
    settle(half, at + 100, 10, 50)
    record(at + 100, "反向严重异常，减半意图仅成交 10 张", 50, half)
    book = load(data(book), book.account)
    book.monitor(at, 2)
    if book.exits[SYMBOL].target != 30:
        raise Denied("重启导致重复减半")
    at += FIVE
    book.monitor(at, level_for(-3, -3))
    (urgent,) = book.dispatch(at, {})
    if urgent.quantity != 50 or urgent.ioc or not urgent.reduce_only:
        raise Denied("三级熔断退出量或方向错误")
    settle(urgent, at + 100, 35, 15, protect=False)
    record(at + 100, "同向严重异常，三级全平仅成交 35 张", 15, urgent)
    book.protection_action(SYMBOL, at + 2100, online=False)
    if book.dispatch(at + 2100, {}):
        raise Denied("断网时不应生成可执行退出")
    record(at + 2100, "保护超时且断网，保留未解决状态", 15)
    book.restore(at + 2200, account_ok=True, orders_ok=True, market_ok=True, protections_ok=False)
    (final,) = book.dispatch(at + 2200, {})
    settle(final, at + 2300, 15, 0)
    record(at + 2300, "重连先核实实仓，按差额退出且核实无挂单", 0, final)
    at += 6 * HOUR
    book.monitor(at, 0)
    book.restore(at, account_ok=True, orders_ok=True, market_ok=True, protections_ok=True)
    if book.breaker.level != 3:
        raise Denied("三级冷却到期后自动恢复")
    record(at, "冷却届满仍处三级，等待人工核对", 0)
    book.recover(at, flat_at_exchange=True, no_orders=True, reviewed=True, confirmed=True)
    record(at, "注入人工复核和二次确认后解除三级", 0)
    return timeline


def report() -> dict:
    return {
        "类别": "离线故障注入",
        "数据": "构造场景，非交易所回报",
        "处理人": "自动化回放",
        "告警送达": "仅测试本地状态，不发送邮件",
        "下单": "禁止",
        "多仓": replay(Side.LONG),
        "空仓": replay(Side.SHORT),
    }
