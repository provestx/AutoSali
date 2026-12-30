"""在途净仓的交叉取证。只读原委托，绝不从净仓推定终态。"""

from .demo_session_orders import restore
from .demo_session_receipts import receipt
from .okx.demo import DemoAPI, DemoError
from .okx.wire import Rejected, number


def recover(binding, session_id, leg, account, problem):
    api = binding.api
    pending = leg["pending"]
    body = pending["body"]
    key, symbol = body["clOrdId"], body["instId"]
    oid = pending.get("ordId")
    if not (
        type(api) is DemoAPI
        and not body["reduceOnly"]
        and pending["sessionId"] == session_id
        and not account.orders
        and not pending.get("cancelRequested")
        and api._submitted.get(key) == body
        and (
            problem.get("faultKind") in ("not_found", "timeout", "network")
            or problem.get("faultCheck") == "receipt_total"
        )
    ):
        return None
    order = restore(pending)
    if pending["state"] == "unknown" and key in api._unresolved_ids:
        # 首次响应也丢失时，只接受与本次已交给传输的完整报文匹配的唯一历史终态。
        detail = api.historical_order(symbol, key, order.created_ms, exchange_id=api._ids.get(key))
    elif (
        pending["state"] == "accepted"
        and oid
        and api._ids.get(key) == oid
        and key in api._owned
        and not leg.get("issue")
    ):
        try:
            detail = api.order(symbol, key, exchange_id=oid)
        except DemoError as exc:
            if exc.kind not in ("not_found", "timeout", "network"):
                raise
            detail = api.historical_order(symbol, key, order.created_ms, exchange_id=oid)
    else:
        return None
    if not detail or detail["state"] not in ("filled", "canceled", "mmp_canceled"):
        return None
    oid = detail["ordId"]
    if api._ids.get(key) != oid:
        raise Rejected("历史委托归属不符")
    rows = api.fills(symbol, since=order.created_ms)
    fills = [f for f in rows if f["ordId"] == oid or f.get("clOrdId") == key]
    if not fills:
        fills = api.fills(symbol, oid)
    if any(row.get("source", "fixture") != binding.source for row in (detail, *fills)):
        raise Rejected("回执来源与会话不符")
    return receipt(
        order, detail, fills, api.receipt_clock(detail, fills), number(pending["accFillSz"])
    )
