"""已暂停的模拟收尾。手动平仓证据只能用于结案，不能推断原请求未送达。"""

from .demo_session_orders import Account, restore
from .okx.contracts import order_shape
from .okx.demo import DemoError
from .okx.wire import Rejected, number, timestamp

WINDOW = 3 * 86_400_000
WAIT = 60_000


class Incomplete(Rejected):
    """只使用本地固定说明，不透传远端原文。"""


def original(leg, session_id):
    p, h = leg["pending"], leg["holding"]
    o = restore(p)
    net = number(h["net"], signed=True)
    sent = p.get("submittedAt")
    if (
        not o.reduce_only
        or o.ioc
        or order_shape(o) != p["body"]
        or p["sessionId"] != session_id
        or p["decisionId"] != h["decisionId"]
        or p.get("threeExit") is not True
        or p.get("cancelRequested") is not False
        or p["state"] != "unknown"
        or o.exchange_id
        or p["trades"]
        or number(p["accFillSz"])
        or h["instId"] != o.symbol
        or o.quantity * o.side != -net
        or type(sent) is not int
        or not 0 < h["openedAt"] <= o.created_ms <= sent
    ):
        raise Incomplete("原只减仓意图、方向、时间或数量未核清。")
    return o, sent


def proof(binding, leg, session_id):
    api = binding.api
    o, sent = original(leg, session_id)
    key, symbol = o.client_id, o.symbol
    binding.validate(api.verify())
    now = api.account_clock()
    # 签名窗口仅约束新接收的请求，不能证明已接收请求的终态。
    if not WAIT <= now - sent or not 0 <= now - o.created_ms < WINDOW:
        raise Incomplete("提交不足一分钟或已超出近三天成交核对范围。")
    if api._running or api._unresolved_ids - {key} or key in api._ids:
        raise Incomplete("仍有执行授权、其他未决委托或原委托号，不能按外部平仓结案。")
    try:
        api.order(symbol, key)
    except DemoError as exc:
        if exc.kind != "not_found" or exc.code != "51603":
            raise
    else:
        raise Incomplete("原委托现已可查，等待常规回执核对。")
    orders = api.closed_orders(symbol, o.created_ms)
    fills = api.fills(symbol, since=o.created_ms)
    if any(r["source"] != binding.source or r.get("clOrdId") == key for r in (*orders, *fills)):
        raise Incomplete("原编号已有记录或来源不符，须核对原单。")
    if len(orders) != 1 or not fills:
        raise Incomplete("需一笔独立的平仓终态及完整逐笔成交，当前记录缺失或有其他委托。")
    row = orders[0]
    side = leg["pending"]["body"]["side"]
    created, updated = timestamp(row["cTime"]), timestamp(row["uTime"])
    if (
        not row["ordinary"]
        or row.get("state") != "filled"
        or row.get("tdMode") != "isolated"
        or row.get("posSide") != "net"
        or row.get("side") != side
        or row.get("reduceOnly") != "true"
        or row.get("ordType") not in ("market", "limit", "ioc", "optimal_limit_ioc")
        or row["ordId"] in api._ids.values()
        or row.get("clOrdId") in api._submitted
        or row.get("clOrdId") == leg["holding"]["clOrdId"]
        or number(row["sz"], positive=True) != o.quantity
        or number(row["accFillSz"], positive=True) != o.quantity
        or not sent < created <= updated <= now
    ):
        raise Incomplete("外部委托的只减仓标识、模式、时间、方向或总量未核清。")
    if (
        any(
            f["ordId"] != row["ordId"]
            or f.get("clOrdId") != row.get("clOrdId")
            or f["side"] != side
            or f["closeType"] != ("6" if side == "buy" else "5")
            or not created <= timestamp(f["fillTime"]) <= updated
            for f in fills
        )
        or sum(number(f["fillSz"], positive=True) for f in fills) != o.quantity
    ):
        raise Incomplete("外部平仓逐笔编号、平仓方向、时间或合计数量不符。")
    if not Account.read(api, api.account_clock, binding.source).flat():
        raise Incomplete("专户仍有仓位、挂单或保护单。")
    # 只保留本机检查点的取证字段，不能将外部成交登记为模型成交。
    return {
        "original": key,
        "submittedAt": sent,
        "instId": symbol,
        "side": side,
        "externalOrder": row["ordId"],
        "updatedAt": updated,
        "quantity": row["accFillSz"],
        "trades": [
            {k: f[k] for k in ("tradeId", "fillTime", "fillSz", "fillPx", "fee", "feeCcy")}
            for f in fills
        ],
    }
