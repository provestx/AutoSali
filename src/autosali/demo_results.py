"""仅投影已持久化的本场模拟事件。结果不参与交易授权、仓位或预算计算。"""

from collections import defaultdict
from decimal import Decimal as D
from decimal import localcontext

from .okx.wire import Rejected, number

MONEY = ("currentNet", "sessionNet", "currentGross", "exitEstimate")
TOTALS = ("sessionNet", "grossRealized", "actualFees", "actualFunding", "netRealized")
COUNTS = (
    "predictedLong",
    "predictedShort",
    "predictedFlat",
    "openedLong",
    "openedShort",
    "closedOrders",
    "fillCount",
    "costSkipped",
)


def text(x):
    return format(x, "f")


def fill_metrics(row, face):
    if row.get("feeCcy") != "USDT" or not row.get("fee"):
        return {}
    with localcontext() as ctx:
        ctx.prec = 100
        return _fill(row, face)


def _fill(row, face):
    fee = number(row["fee"], signed=True)
    result = {}
    if row.get("fillPnl"):
        result["fillNet"] = text(number(row["fillPnl"], signed=True) + fee)
    if face:
        unit = (
            number(face, positive=True)
            * number(row["fillSz"], positive=True)
            * number(row["fillPx"], positive=True)
        )
        result["actualFeeBps"] = format(-fee * 10000 / unit, ".10f")
    return result


class Results:
    def __init__(self, sid):
        self.sid = sid
        self.counts = dict.fromkeys(COUNTS, 0)
        self.trades = defaultdict(dict)
        self.orders = set()
        self.bad = set()
        self.signals = set()

    def record(self, row):
        kind = row["kind"]
        symbol = row.get("instId")
        if kind == "forecast" and row.get("predictionKind") == "fifteen_minute":
            key = (symbol, row.get("targetStart"))
            if (
                symbol
                and type(key[1]) is int
                and type(row.get("decisionUp")) is bool
                and key not in self.signals
            ):
                self.counts["predictedLong" if row["decisionUp"] else "predictedShort"] += 1
                self.signals.add(key)
        if kind == "risk" and row.get("predictionKind") == "three_minute":
            key = (symbol, row.get("targetStart"))
            if (
                key not in self.signals
                and row.get("side") in ("long", "short", "flat")
                and not row.get("reused")
            ):
                self.counts["predicted" + row["side"].title()] += 1
                self.signals.add(key)
        if kind == "risk" and row.get("costSkipped") is True:
            self.counts["costSkipped"] += 1
        if kind != "fill":
            return
        key = row["tradeId"]
        part = tuple(
            row.get(k)
            for k in (
                "ordId",
                "side",
                "fillTime",
                "fillSz",
                "fillPx",
                "fee",
                "feeCcy",
                "fillPnl",
                "reduceOnly",
            )
        )
        if key in self.trades[symbol]:
            if self.trades[symbol][key] != part:
                self.bad.add(symbol)
            return
        self.trades[symbol][key] = part
        self.counts["fillCount"] += 1
        order = (symbol, row.get("ordId"))
        if order not in self.orders and order[1] and type(row.get("reduceOnly")) is bool:
            self.orders.add(order)
            self.counts[
                "closedOrders"
                if row["reduceOnly"]
                else "openedLong"
                if row["side"] == "buy"
                else "openedShort"
            ] += 1

    def reconcile(self, account, evidence, book):
        totals = []
        positions = {p["instId"]: p for p in account["positions"]}
        with localcontext() as ctx:
            ctx.prec = 80
            for symbol, rows in sorted(self.trades.items()):
                item = {"symbol": symbol}
                totals.append(item)
                if not evidence or symbol in self.bad or evidence.get("uncertain"):
                    continue
                try:
                    self._symbol(
                        symbol, rows, positions.get(symbol), evidence, item, book.get(symbol)
                    )
                except (Rejected, KeyError, TypeError, ValueError, ArithmeticError):
                    # 仅本币损益待核实，不使用猜测的金额，不能影响原仓保护。
                    continue
        start, now = account.get("startedAt"), account.get("sampledAt")
        if type(now) is int and type(start) is int and now - start >= 60_000:
            account["reductionsPerHour"] = format(
                D(self.counts["closedOrders"]) * 3600000 / (now - start), ".6f"
            )
        account.update(self.counts, symbolTotals=totals)

    @staticmethod
    def _symbol(symbol, rows, pos, proof, item, leg):
        bills = proof["trades"].get(symbol, {})
        if bills.keys() != rows.keys() or symbol in proof["bad"]:
            return
        gross = fee = net = current_fee = current_pnl = D(0)
        opened = None
        for key, (oid, side, at, qty, px, cost, ccy, pnl, reduce) in sorted(
            rows.items(), key=lambda x: x[1][2]
        ):
            if ccy != "USDT" or side not in ("buy", "sell") or type(reduce) is not bool:
                return
            amount = number(qty, positive=True) * (1 if side == "buy" else -1)
            charge = number(cost, signed=True)
            realized = number(pnl, signed=True)
            if (
                bills[key] != charge
                or proof.get("orders", {}).get((symbol, key), oid) != oid
                or (reduce and (amount * net >= 0 or abs(amount) > abs(net)))
                or (not reduce and amount * net < 0)
            ):
                return
            if not net:
                opened = at
                current_fee = current_pnl = D(0)
            net += amount
            current_fee += charge
            current_pnl += realized
            fee += charge
            gross += realized
        if net != (number(pos["pos"], signed=True) if pos else D(0)):
            return
        funding = proof["funding"].get(symbol, [])
        paid = sum((v for _, v in funding), D(0))
        realized = gross + fee + paid
        unrealized = D(0)
        if pos:
            running_funding = sum((v for t, v in funding if t >= opened), D(0))
            unrealized = number(pos["upl"], signed=True)
            # OKX realizedPnl 已含 fee 和 fundingFee，不可再扣。只认组成项与本轮流水一致的逐仓净仓。
            cumulative = number(pos["realizedPnl"], signed=True)
            if (
                number(pos["fee"], signed=True) != current_fee
                or number(pos["fundingFee"], signed=True) != running_funding
                or abs(cumulative - (current_pnl + current_fee + running_funding)) > D("0.00000001")
            ):
                return
            if leg and leg.get("face"):
                pos["exitEstimate"] = text(
                    abs(net)
                    * number(pos["markPx"], positive=True)
                    * number(leg["face"], positive=True)
                    * D(".0005")
                )
            pos.update(
                currentGross=text(current_pnl),
                currentNet=text(unrealized + cumulative),
                sessionNet=text(realized + unrealized),
            )
        item.update(
            sessionNet=text(realized + unrealized),
            grossRealized=text(gross),
            actualFees=text(fee),
            actualFunding=text(paid),
            netRealized=text(realized),
        )
