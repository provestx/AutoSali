"""单个逐仓净持仓的模拟委托。输入是独立意图，不读取模型、密钥或历史演练账本。"""

import time
from dataclasses import dataclass, field
from decimal import Decimal
from uuid import uuid4

from .demo_session_receipts import Position, Receipt, ReceiptCheck, position, protected
from .demo_session_signal import Decision
from .ledger.types import Order
from .market import DAY, HOUR
from .models import Side
from .okx.account import Funds, funds
from .okx.contracts import identifier, order_shape
from .okx.wire import Rejected, check_symbol, number, objects
from .risk.portfolio import Exposure, allocate

ZERO = Decimal(0)
QUOTE_MS = 5_000


def amount(value: Decimal | None) -> str | None:
    return format(value, "f") if value is not None else None


@dataclass(repr=False)
class Account:
    balance: Funds
    positions: dict[str, Position]
    orders: list[dict] = field(repr=False)
    stops: list[dict] = field(repr=False)
    assets: dict | None = field(default=None, repr=False)

    read_span_ms: int | None = None
    read_at_ms: int | None = None

    @classmethod
    def read(cls, api, clock, source):
        started = time.monotonic_ns()
        balances = getattr(api, "balance_overview", api.balance)()
        rows = objects(api.positions())
        orders = objects(api.open_orders())
        stops = objects(api.stops())
        now = getattr(api, "account_clock", clock)()
        for record in (balances, *rows, *orders, *stops):
            if record.get("source", "fixture") != source:
                raise Rejected("账户快照的来源与会话不一致")
        actual = {}
        for row in rows:
            symbol = check_symbol(row.get("instId"))
            held = position([row], symbol, now)
            if held:
                if symbol in actual:
                    raise Rejected("同一合约出现多条净持仓")
                actual[symbol] = held
        return cls(
            funds(balances, now),
            actual,
            orders,
            stops,
            balances.get("assetOverview"),
            (time.monotonic_ns() - started) // 1_000_000,
            now,
        )

    def view(self) -> dict:
        # 这些是当前持仓期间的交易所累计值，不与逐笔费用重复相加。平仓后不能推测为零。
        def total(field):
            values = [getattr(p, field) for p in self.positions.values()]
            return amount(sum(values, ZERO)) if values and None not in values else None

        return {
            "realizedPnl": total("realized"),
            "fees": total("fees"),
            "fundingFee": total("funding"),
            "equity": amount(self.balance.equity),
            "available": amount(self.balance.available),
            "balanceAt": self.balance.updated_ms,
            "accountReadMs": self.read_span_ms,
            "upl": amount(sum((p.unrealized for p in self.positions.values()), ZERO)),
            "positions": [
                {
                    "instId": symbol,
                    "pos": amount(p.net),
                    "avgPx": amount(p.average),
                    "markPx": amount(p.mark),
                    "upl": amount(p.unrealized),
                    "realizedPnl": amount(p.realized),
                    "fee": amount(p.fees),
                    "fundingFee": amount(p.funding),
                    "uTime": p.at_ms,
                }
                for symbol, p in sorted(self.positions.items())
            ],
            "openOrders": len(self.orders),
            "stops": len(self.stops),
        }

    def flat(self):
        return not (self.positions or self.orders or self.stops)

    def confirmed(self, symbol: str, expected: Decimal):
        if set(self.positions) != ({symbol} if expected else set()) or (
            expected and self.positions[symbol].net != expected
        ):
            raise Rejected("委托、成交与实际净仓不符")

    def covered(self, holding: dict, now: int) -> bool:
        if "parts" in holding:
            parts = holding["parts"]
            net = number(holding["net"], signed=True)
            if not (
                2 <= len(parts) <= 5
                and len(self.stops) == len(parts)
                and len({p["clOrdId"] for p in parts}) == len(parts)
                and len({s.get("algoId") for s in self.stops}) == len(parts)
                and sum(number(p["net"], signed=True) for p in parts) == net
            ):
                return False
            return all(
                net * number(p["net"], signed=True) > 0
                and protected(
                    [s for s in self.stops if s.get("algoClOrdId") == p["clOrdId"]],
                    holding["instId"],
                    p["clOrdId"],
                    number(p["net"], signed=True),
                    number(p["backup"], positive=True),
                    now,
                )
                for p in parts
            )
        return protected(
            self.stops,
            holding["instId"],
            holding["clOrdId"],
            number(holding["net"], signed=True),
            number(holding["backup"], positive=True),
            now,
        )


def opening(decision: Decision, account: Account, now: int) -> Order:
    proposal = decision.proposal
    if not proposal or not account.flat():
        raise Rejected("仅在专户空仓、无挂单且有独立意图时允许首仓")
    signal = decision.forecast
    entry = proposal.entry
    if (
        entry.instrument.symbol != check_symbol(signal.symbol)
        or entry.close_ms != signal.at_ms
        or entry.close_ms % DAY
        or not 0 <= now - entry.close_ms < HOUR
        or not 0 <= now - proposal.quote_ms < QUOTE_MS
        or entry.terms.equity != account.balance.equity
        or entry.terms.available != account.balance.available
    ):
        raise Rejected("模拟信号、盘口时效或权益核对不符")
    plan = allocate(
        entry.instrument,
        entry.side,
        entry.limit,
        entry.normal,
        entry.backup,
        entry.terms,
        proposal.limits,
        Exposure(),
        Exposure(),
        ZERO,
        entry.requested,
    )
    return Order(
        uuid4().hex,
        signal.symbol,
        entry.side,
        entry.version,
        plan.quantity,
        now,
        False,
        True,
        entry.limit,
        signal=entry,
        reservation=plan.exposure,
        leverage=plan.leverage,
    )


def reduce_only(holding: dict, account: Account, now: int) -> Order:
    symbol = check_symbol(holding["instId"])
    net = number(holding["net"], signed=True)
    account.confirmed(symbol, net)
    if not net or account.orders:
        raise Rejected("只减仓前尚未核实余仓或普通挂单")
    side = Side.SHORT if net > 0 else Side.LONG
    return Order(uuid4().hex, symbol, side, holding["version"], abs(net), now, True, False, None)


def intent(order: Order, decision_id: str, reference: Decimal, session_id: str) -> dict:
    return {
        "body": order_shape(order),
        "decisionId": decision_id,
        "referencePx": amount(reference),
        "sessionId": session_id,
        "created": order.created_ms,
        "version": order.version,
        "reserve": {
            "normal": amount(order.reservation.normal),
            "backup": amount(order.reservation.backup),
            "margin": amount(order.reservation.margin),
            "notional": amount(order.reservation.notional),
        },
        "normal": amount(order.signal.normal) if order.signal else None,
        "ordId": "",
        "accFillSz": "0",
        "trades": {},
        "state": "intent",
        "cancelRequested": False,
    }


def restore(pending: dict) -> Order:
    """恢复只为查询核对。没有 Entry，不能用恢复对象重新生成首仓报文。"""
    body = pending["body"]
    if body["side"] not in ("buy", "sell") or type(body["reduceOnly"]) is not bool:
        raise Rejected("待核对委托记录异常")
    return Order(
        identifier(body["clOrdId"]),
        check_symbol(body["instId"]),
        Side.LONG if body["side"] == "buy" else Side.SHORT,
        pending["version"],
        number(body["sz"], positive=True),
        pending["created"],
        body["reduceOnly"],
        body["ordType"] == "ioc",
        number(body["px"], positive=True) if "px" in body else None,
        exchange_id=pending["ordId"],
    )


def order_event(pending: dict, state: str, *, remote=False) -> dict:
    body = pending["body"]
    return {
        "kind": "order",
        "source": "okx_demo" if remote else "local",
        "state": state,
        **{key: body[key] for key in ("instId", "clOrdId", "side", "sz", "reduceOnly", "ordType")},
        **{key: pending[key] for key in ("decisionId", "ordId", "accFillSz", "referencePx")},
        "px": body.get("px"),
        "createdAt": pending["created"],
        "submittedAt": pending.get("submittedAt"),
        "updatedAt": pending.get("updatedAt"),
    }


def reconcile(pending: dict, result: Receipt, account: Account, holding: dict | None, source: str):
    """只在成交全集、实际净仓及挂单同时匹配后才认领。旧成交字段不可改写。"""
    order = restore(pending)
    if pending["state"] in ("live", "partially_filled") and result.at_ms < pending["updatedAt"]:
        raise Rejected("委托更新时间倒退，须核实最新状态")
    base = number(holding["net"], signed=True) if holding else ZERO
    increase = pending.get("increase")
    if increase is not None:
        if (
            not holding
            or order.reduce_only
            or holding["instId"] != order.symbol
            or holding["clOrdId"] != increase["client"]
            or holding["net"] != increase["net"]
            or order.side * base <= 0
            or order.quantity > abs(base)
            or len(holding.get("parts", [])) >= 5
            or order.side
            * (number(pending["normal"], positive=True) - number(holding["normal"], positive=True))
            < 0
            or order.side
            * (
                number(pending["body"]["attachAlgoOrds"][0]["slTriggerPx"], positive=True)
                - number(holding["backup"], positive=True)
            )
            < 0
        ):
            raise Rejected("增持前的仓位或保护不符")
    elif order.reduce_only != bool(holding) or (
        holding
        and (
            holding["instId"] != order.symbol
            or order.side * base >= 0
            or order.quantity > abs(base)
        )
    ):
        raise Rejected("减仓归属或方向异常")
    net = base + order.side * result.cumulative
    if (
        result.terminal
        and pending["state"] == "accepted"
        and ("entryUntil" in pending or pending.get("threeExit"))
    ):
        # 只允许原编号与原方向范围内的短暂快照差；不得将反向或超额仓视为延迟。
        actual = account.positions.get(order.symbol)
        qty = actual.net if actual else ZERO
        if qty != net and min(base, base + order.side * order.quantity) <= qty <= max(
            base, base + order.side * order.quantity
        ):
            raise ReceiptCheck("receipt_position", retry=True)
        if (
            len(account.orders) == 1
            and account.orders[0].get("ordId") == result.order_id
            and account.orders[0].get("clOrdId") == order.client_id
        ):
            raise ReceiptCheck("receipt_orders", retry=True)
        if (
            not net
            and holding
            and len(account.stops) == 1
            and account.stops[0].get("algoClOrdId") == holding["clOrdId"]
        ):
            raise ReceiptCheck("receipt_stops", retry=True)
    account.confirmed(order.symbol, net)
    if result.terminal:
        if account.orders:
            raise Rejected("委托已返回终态，仍有普通挂单待核实")
    elif len(account.orders) != 1 or any(
        account.orders[0].get(key) != value
        for key, value in {
            "instId": order.symbol,
            "ordId": result.order_id,
            "clOrdId": order.client_id,
        }.items()
    ):
        raise Rejected("尚未核实部分成交或在途余单")
    reference = number(pending["referencePx"], positive=True)
    trades = {
        t.trade_id: {
            "kind": "fill",
            "source": source,
            "decisionId": pending["decisionId"],
            "instId": order.symbol,
            "ordId": result.order_id,
            "clOrdId": order.client_id,
            "tradeId": t.trade_id,
            "side": pending["body"]["side"],
            "fillTime": t.at_ms,
            "fillSz": amount(t.quantity),
            "fillPx": amount(t.price),
            "fee": amount(t.fee),
            "feeCcy": "USDT",
            "fillPnl": amount(t.pnl),
            "slippageBps": amount((t.price - reference) * order.side * 10000 / reference),
            "referencePx": pending["referencePx"],
        }
        for t in result.trades
    }
    if any(trades.get(key) != old for key, old in pending["trades"].items()):
        raise Rejected("已记录成交发生变化或缺失")
    events = [value for key, value in trades.items() if key not in pending["trades"]]
    updated = {
        **pending,
        "ordId": result.order_id,
        "updatedAt": result.at_ms,
        "accFillSz": amount(result.cumulative),
        "state": result.state,
        "trades": trades,
    }
    if updated != pending:
        events.insert(0, order_event(updated, result.state, remote=True))
    if not result.terminal:
        return updated, holding, events
    if increase is not None and result.cumulative:
        holding = increased(holding, pending, net)
    if net and not holding:
        holding = {
            "instId": order.symbol,
            "clOrdId": order.client_id,
            "version": order.version,
            "decisionId": pending["decisionId"],
            "normal": pending["normal"],
            "exitAt": pending.get("exitAt"),
            "openedAt": result.at_ms,
            "backup": pending["body"]["attachAlgoOrds"][0]["slTriggerPx"],
        }
    return None, {**holding, "net": amount(net)} if net else None, events


def increased(held, pending, net):
    body = pending["body"]
    parts = held.get("parts", [{k: held[k] for k in ("clOrdId", "net", "backup", "decisionId")}])
    part = {
        "clOrdId": body["clOrdId"],
        "net": amount(net - number(held["net"], signed=True)),
        "backup": body["attachAlgoOrds"][0]["slTriggerPx"],
        "decisionId": pending["decisionId"],
    }
    return dict(
        held,
        net=amount(net),
        parts=[*parts, part],
        lastClient=body["clOrdId"],
        normal=pending["normal"],
        backup=part["backup"],
    )
