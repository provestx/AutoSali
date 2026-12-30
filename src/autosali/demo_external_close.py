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
        or p["state"] not in ("unknown", "rejected")
        or (p["state"] == "rejected" and leg.get("rejectedExit") != p)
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


def proofs(binding, legs, session_id):
    keys = {leg["pending"]["body"]["clOrdId"] for leg in legs}
    if len(keys) != len(legs):
        raise Incomplete("多个合约原委托号冲突。")
    rows = [proof(binding, leg, session_id, keys) for leg in legs]
    if len({r["instId"] for r in rows}) != len(rows):
        raise Incomplete("原仓合约冲突。")
    return rows


def proof(binding, leg, session_id, keys):
    api = binding.api
    o, sent = original(leg, session_id)
    key, symbol = o.client_id, o.symbol
    binding.validate(api.verify())
    now = api.account_clock()
    # 签名窗口仅约束新接收的请求，不能证明已接收请求的终态。
    if not WAIT <= now - sent or not 0 <= now - o.created_ms < WINDOW:
        raise Incomplete("提交不足一分钟或已超出近三天成交核对范围。")
    if api._running or api._unresolved_ids - keys or key in api._ids:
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
    if any(r["source"] != binding.source or r.get("clOrdId") in keys for r in (*orders, *fills)):
        raise Incomplete("原编号已有记录或来源不符，须核对原单。")
    if not orders:
        raise Incomplete("未查到原意图之后的独立平仓历史委托。")
    ids = {r["ordId"] for r in orders}
    client_ids = [r["clOrdId"] for r in orders if r.get("clOrdId")]
    if (
        len(ids) != len(orders)
        or len(set(client_ids)) != len(client_ids)
        or sum(number(r["sz"], positive=True) for r in orders) != o.quantity
    ):
        raise Incomplete("同币还有其他历史委托或数量不符，无法确认手动平仓。")
    if any(f["ordId"] not in ids and timestamp(f["fillTime"]) >= o.created_ms for f in fills):
        raise Incomplete("原意图后出现其他委托号的同币成交，不能归入手动平仓。")
    if len({f["tradeId"] for f in fills}) != len(fills):
        raise Incomplete("同币逐笔编号重复。")
    parts = [
        _part(api, leg, o, sent, now, row, fills)
        for row in sorted(orders, key=lambda row: row["ordId"])
    ]
    if not Account.read(api, api.account_clock, binding.source).flat():
        raise Incomplete("专户仍有仓位、挂单或保护单。")
    return (
        parts[0]
        if len(parts) == 1
        else {
            "original": key,
            "submittedAt": sent,
            "instId": symbol,
            "quantity": format(o.quantity, "f"),
            "parts": parts,
        }
    )


def _part(api, leg, o, sent, now, row, fills):
    key, symbol = o.client_id, o.symbol
    side = leg["pending"]["body"]["side"]
    created, updated = timestamp(row["cTime"]), timestamp(row["uTime"])
    if not row["ordinary"] or row.get("state") != "filled":
        raise Incomplete("外部委托不是已完全成交的普通委托。")
    if row.get("tdMode") != "isolated" or row.get("posSide") != "net":
        raise Incomplete("外部委托不符合逐仓净持仓模式。")
    if row.get("side") != side or row.get("reduceOnly") != "true":
        raise Incomplete("外部委托方向或只减仓标识不符。")
    if row.get("ordType") not in ("market", "limit", "ioc", "optimal_limit_ioc"):
        raise Incomplete("外部平仓委托类型不支持。")
    if (
        row["ordId"] in api._ids.values()
        or row.get("clOrdId") in api._submitted
        or row.get("clOrdId") == leg["holding"]["clOrdId"]
    ):
        raise Incomplete("平仓编号与本场已有委托冲突。")
    quantity = number(row["sz"], positive=True)
    if number(row["accFillSz"], positive=True) != quantity:
        raise Incomplete("平仓委托数量或累计成交与原仓不符。")
    if not sent < created <= updated <= now:
        raise Incomplete("平仓创建或更新时间超出原请求后的核验窗口。")
    # begin 筛选 ts（记录生成），并不保证 fillTime 在窗口内。
    # 保留同合约查询对原号和并发活动的检查，独立按交易所号再查一遍成交全集。
    selected = []
    for f in fills:
        if f["ordId"] == row["ordId"]:
            selected.append(f)
    if not selected:
        raise Incomplete("同币明细未查到该平仓委托号的成交。")
    direct = api.fills(symbol, row["ordId"], since=o.created_ms)
    if not direct:
        raise Incomplete("按交易所委托号复查时缺少逐笔成交。")

    def identity(items):
        return {
            item["tradeId"]: {k: v for k, v in item.items() if k != "observedAt"} for item in items
        }

    if len(selected) != len(direct) or identity(selected) != identity(direct):
        raise Incomplete("按合约与按委托号查询的逐笔明细不一致。")
    fills = sorted(selected, key=lambda f: (timestamp(f["fillTime"]), f["tradeId"]))
    verify_trades(row, fills, side, sent, now, quantity)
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


def verify_trades(row, fills, side, sent, now, quantity):
    """确认同一委托的成交集合。时间边界例外必须由独立终态中的末笔信息印证。"""
    created, updated = timestamp(row["cTime"]), timestamp(row["uTime"])
    last_time = max(timestamp(f["fillTime"]) for f in fills)
    last = next((f for f in fills if f["tradeId"] == row.get("tradeId")), None)
    if row.get("tradeId") and (not last or timestamp(last["fillTime"]) != last_time):
        raise Incomplete("历史委托的末笔成交编号与逐笔记录不符。")
    if row.get("fillTime") and timestamp(row["fillTime"]) != last_time:
        raise Incomplete("历史委托末笔成交时刻与逐笔记录不符。")
    if last:
        for field in ("fillPx", "fillSz"):
            if row.get(field) and number(row[field], positive=True) != number(
                last[field], positive=True
            ):
                raise Incomplete("末笔成交价格或数量与历史委托不符。")
    corroborated = bool(last and row.get("fillTime"))
    closing, generic = ("6", "1") if side == "buy" else ("5", "2")
    for f in fills:
        if f["ordId"] != row["ordId"]:
            raise Incomplete("交易所委托号与平仓明细不一致。")
        if f.get("clOrdId") != row.get("clOrdId"):
            if f.get("clOrdId") and row.get("clOrdId"):
                raise Incomplete("平仓明细与历史委托的客户编号冲突。")
            if not corroborated:
                raise Incomplete("客户编号单侧缺失，缺少末笔成交编号和时间交叉证明。")
        if f["side"] != side:
            raise Incomplete("逐笔买卖方向与只减仓委托不一致。")
        subtype = f["subType"]
        if subtype in ("3", "4"):
            raise Incomplete("逐笔交易类型为开仓，不能认作手动平仓。")
        if subtype not in (closing, generic, None):
            raise Incomplete("逐笔交易类型与平仓方向矛盾或不受支持。")
        if subtype != closing and not corroborated:
            raise Incomplete("逐笔缺少明确平仓类型，且无末笔编号和时间交叉证明。")
        at = timestamp(f["fillTime"])
        if not sent < at <= now:
            raise Incomplete("逐笔成交时间早于原提交或晚于核验时刻。")
        # cTime、uTime 属于订单记录。只对末笔有独立印证的轻微跨界放行。
        if not created <= at <= updated and (
            not corroborated or max(created - at, at - updated) > 1000
        ):
            raise Incomplete(
                "成交早于委托创建，缺少有效时间证明。"
                if at < created
                else "成交晚于委托更新，缺少有效时间证明。"
            )
    total = sum(number(f["fillSz"], positive=True) for f in fills)
    if total != quantity:
        raise Incomplete("逐笔合计少于原仓数量。" if total < quantity else "逐笔合计超过原仓数量。")
