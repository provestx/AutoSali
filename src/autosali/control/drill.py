"""用隔离账本验证持久化发单边界。所有构造回报仅在本进程内流转。"""

from decimal import Decimal as D
from uuid import uuid4

from autosali.ledger.book import Book
from autosali.ledger.dispatch import Dispatch
from autosali.ledger.repository import Journal
from autosali.ledger.types import Entry, Reason, Status
from autosali.market import HOUR
from autosali.models import Instrument, Side
from autosali.okx.contracts import stop_evidence
from autosali.okx.wire import Rejected, now_ms
from autosali.ops import Lease
from autosali.risk.portfolio import StudyLimits, Terms
from autosali.store import MarketStore

from .practice import DEMO_SYMBOL


def reserve_case(conn, account: str, side: Side, t: int):
    journal = Journal(conn)
    journal.create(
        Book(
            account,
            StudyLimits("B", D(".2"), D(".01"), 2, 2000),
            reconciled=True,
            pool={DEMO_SYMBOL},
        )
    )
    instrument = Instrument(DEMO_SYMBOL, D(".1"), D(1), D(1), D(".1"), D(10), 1)
    liquidation = D(0 if side == Side.LONG else 200)
    terms = Terms(D(10000), D(10000), D(100), D(0), D(0), D(1), {1: liquidation})
    entry = Entry(
        instrument, side, 1, t, D(100), D(100), D(100 - 2 * side), D(100 - 5 * side), terms
    )

    def reserve(book):
        book.monitor(t, 0)
        book.reserve(entry, t)

    journal.apply(account, "signal", "预占双预算", t, reserve)
    return next(iter(journal.read(account).orders))


def fixture(body, oid, at, quantity):
    return {
        **body,
        "instType": "SWAP",
        "ordId": oid,
        "tradeId": oid + "1",
        "state": "filled" if body["sz"] == quantity else "canceled",
        "reduceOnly": str(body["reduceOnly"]).lower(),
        "accFillSz": quantity,
        "fillSz": quantity,
        "fillPx": "100",
        "fillTime": str(at),
        "fillFeeCcy": "USDT",
        "fillFee": "0",
    }


def require(condition):
    if not condition:
        raise Rejected("发单演练未通过，请检查离线账本")


def trial(conn, side: Side, at: int):
    account = "offline-drill-" + uuid4().hex
    t = at // HOUR * HOUR
    journal = Journal(conn)
    with Lease(conn, account) as lease:
        key = reserve_case(conn, account, side, t)
        opening = Dispatch(lease).claim(key, t + 1)
        require(opening and opening["sz"] == "100" and opening["ordType"] == "ioc")
    # 构造丢回执。释放独占权并重新读取数据库，不能靠内存去重。
    with Lease(conn, account) as lease:
        dispatch = Dispatch(lease)
        require(journal.read(account).orders[key].status == Status.UNKNOWN)
        require(dispatch.claim(key, t + 10) is None)
        fill = fixture(opening, "101", t + 100, "60")
        require(
            dispatch.reconcile(key, [fill, fill], actual=D(60 * side), no_orders=True, at=t + 120)
        )
        require(len(journal.read(account).trades) == 1)

        def verify(book):
            proof = stop_evidence(
                {
                    "instType": "SWAP",
                    "instId": DEMO_SYMBOL,
                    "algoId": "201",
                    "state": "live",
                    "tdMode": "isolated",
                    "posSide": "net",
                    "ordType": "conditional",
                    "slTriggerPxType": "mark",
                    "slOrdPx": "-1",
                    "reduceOnly": "true",
                    "side": "sell" if side == Side.LONG else "buy",
                    "sz": "60",
                    "slTriggerPx": opening["attachAlgoOrds"][0]["slTriggerPx"],
                },
                DEMO_SYMBOL,
                "201",
                t + 150,
            )
            require(
                book.verify(
                    DEMO_SYMBOL,
                    proof,
                    t + 150,
                    mark=D(100),
                    liquidation=D(0 if side == Side.LONG else 200),
                    dynamic_buffer=D(1),
                )
            )

        journal.apply(account, "proof", "验证止损覆盖", t + 150, verify)

        def exit_all(book):
            book.request_exit(DEMO_SYMBOL, D(0), Reason.EMERGENCY)
            book.dispatch(t + 200, {})

        journal.apply(account, "exit", "生成紧急退出意图", t + 200, exit_all)
        orders = journal.read(account).active(DEMO_SYMBOL)
        require(len(orders) == 1)
        exit_key = orders[0].client_id
        closing = dispatch.claim(exit_key, t + 201)
        require(
            closing
            and closing["reduceOnly"]
            and closing["sz"] == "60"
            and closing["side"] != opening["side"]
            and closing["ordType"] == "market"
        )
        require(
            dispatch.reconcile(
                exit_key,
                [fixture(closing, "102", t + 220, "60")],
                actual=D(0),
                no_orders=True,
                at=t + 230,
            )
        )
        saved = journal.read(account)
        require(not saved.occupied() and not saved.positions and len(saved.trades) == 2)
        return {
            "direction": "多" if side == Side.LONG else "空",
            "id": key,
            "requested": opening["sz"],
            "filled": str(saved.orders[key].filled),
            "protected": str(proof_qty(journal, account)),
            "reduced": str(saved.orders[exit_key].filled),
            "remaining": "0",
        }


def proof_qty(journal, account):
    row = journal.conn.execute(
        """SELECT changes->'positions'->%s->'protection'->>'quantity'
      FROM offline_journal WHERE account=%s AND event_id='proof'""",
        (DEMO_SYMBOL, account),
    ).fetchone()
    require(row and D(row[0]) == 60)
    return row[0]


def rehearse(conn):
    at = now_ms()
    store = MarketStore(conn)
    store.snapshot(at, "发单演练", {"at": at, "complete": False, "legs": []})
    legs = [trial(conn, side, at) for side in (Side.LONG, Side.SHORT)]
    result = {"at": now_ms(), "complete": True, "legs": legs}
    store.snapshot(result["at"], "发单演练", result)
    return result
