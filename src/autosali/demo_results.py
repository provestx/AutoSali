"""仅投影已持久化的本场模拟事件。结果不参与交易授权、仓位或预算计算。"""

from collections import defaultdict
from decimal import Decimal as D
from decimal import localcontext

from .demo_experiment_risk import EXIT_SLIP
from .okx.wire import Rejected, number

# 研究文件仍用原协议的 MONEY、TOTALS 白名单。新增压力值只用于本机展示。
PROJECTION_VERSION = 2
EXIT_FEE = D(".0005")
ESTIMATES = ("exitEstimate", "exitImpactEstimate", "stressExitNet")
PROFIT = ("sessionNet", "netRealized", "unrealized")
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
    KINDS = ("fill", "forecast", "risk")

    @classmethod
    def replay(cls, conn, sid, source):
        # 数据库只选择事件大类，具体周期、意图和去重逻辑由与在线相同的 record 判定。
        result = cls(sid, source)
        for (row,) in conn.execute(
            """SELECT payload FROM snapshots WHERE category='demo_events'
               AND payload->>'sessionId'=%s AND payload->>'kind'=ANY(%s) ORDER BY id""",
            (sid, list(cls.KINDS)),
        ):
            result.record(row)
        return result

    def __init__(self, sid, source=None):
        self.sid = sid
        self.counts = dict.fromkeys(COUNTS, 0)
        self.trades = defaultdict(dict)
        self.orders = set()
        self.bad = set()
        self.source = source
        self.signals = {}
        self.skips = set()
        self.intents = set()
        self.conflicts = 0
        self.untrusted = False

    def _signal(self, key, direction):
        field = "predicted" + direction.title()
        if key not in self.signals:
            self.signals[key] = field
            self.counts[field] += 1
        elif (old := self.signals[key]) and old != field:
            # 同一模型、币种、周期、目标出现相互矛盾的判向，不能按入库先后选边。
            self.counts[old] -= 1
            self.signals[key] = None
            self.conflicts += 1

    def record(self, row):
        kind = row["kind"]
        symbol = row.get("instId")
        if kind not in self.KINDS:
            return
        if row.get("sessionId", self.sid) != self.sid:
            return
        if self.source:
            expected = self.source if kind == "fill" or self.source == "fixture" else "local"
            if (
                row.get("source") != expected
                or row.get("environment", "demo") != "demo"
                or row.get("x-simulated-trading", "1") != "1"
                or (row.get("dataSource") == "fixture" and self.source != "fixture")
                or row.get("mode", "demo")
                not in (
                    ("demo", "native", "extrapolated")
                    if kind == "forecast"
                    else ("demo", "okx_demo")
                )
            ):
                self.untrusted = True
                return
        if any(
            row.get(field) is not None and not isinstance(row[field], str)
            for field in ("instId", "decisionId", "modelDigest", "tradeId", "ordId")
        ):
            self.untrusted = True
            return
        prediction = row.get("predictionKind")
        target = row.get("targetStart")
        decision = row.get("decisionId")
        key = (symbol, target, prediction, row.get("modelDigest"))
        if isinstance(symbol, str) and type(target) is int and target > 0:
            if kind == "forecast" and prediction == "fifteen_minute":
                if type(row.get("decisionUp")) is bool:
                    self._signal(key, "long" if row["decisionUp"] else "short")
            elif kind == "risk" and prediction == "three_minute":
                if row.get("side") in ("long", "short", "flat") and not row.get("reused"):
                    self._signal(key, row["side"])
            elif kind == "forecast" and prediction == "strategy_intent" and decision:
                self.intents.add((*key, decision))
        if kind == "risk" and row.get("costSkipped") is True:
            identity = (symbol, decision)
            if not decision or identity not in self.skips:
                self.counts["costSkipped"] += 1
                self.skips.add(identity)
        if kind != "fill":
            return
        if not symbol or not row.get("tradeId") or row.get("side") not in ("buy", "sell"):
            self.untrusted = True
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
        for key in (*PROFIT, *ESTIMATES, "attributionGap", "reconciliationIssue"):
            account.pop(key, None)
        positions = {p["instId"]: p for p in account["positions"]}
        with localcontext() as ctx:
            ctx.prec = 80
            for pos in positions.values():
                for name in (*MONEY, *ESTIMATES, "unrealized"):
                    pos.pop(name, None)
            for symbol, rows in sorted(self.trades.items()):
                item = {"symbol": symbol}
                totals.append(item)
                if (
                    self.untrusted
                    or not evidence
                    or symbol in self.bad
                    or evidence.get("uncertain")
                ):
                    continue
                try:
                    self._symbol(
                        symbol, rows, positions.get(symbol), evidence, item, book.get(symbol)
                    )
                except (Rejected, KeyError, TypeError, ValueError, ArithmeticError):
                    # 仅本币损益待核实，不使用猜测的金额，不能影响原仓保护。
                    continue
            try:
                issue = self._aggregate(account, totals, positions, evidence)
            except (Rejected, KeyError, TypeError, ValueError, ArithmeticError):
                # 单独对账失败，不影响执行侧原有的持仓保护和只减仓权限。
                issue = "账单或权益明细不完整"
            if issue:
                account["reconciliationIssue"] = issue
        start, now = account.get("startedAt"), account.get("sampledAt")
        if type(now) is int and type(start) is int and now - start >= 60_000:
            account["reductionsPerHour"] = format(
                D(self.counts["closedOrders"]) * 3600000 / (now - start), ".6f"
            )
        account.update(
            self.counts,
            symbolTotals=totals,
            projectionVersion=PROJECTION_VERSION,
            registeredIntents=len(self.intents),
            predictionConflicts=self.conflicts,
        )

    def _aggregate(self, account, totals, positions, evidence):
        if self.untrusted:
            return "本场事件来源未核实"
        if not evidence or not all(
            isinstance(evidence.get(k), dict) for k in ("trades", "funding")
        ):
            return "账单尚未完整核实"
        if evidence.get("uncertain") or evidence.get("bad") or self.bad:
            return "账单归属或重复成交存在冲突"
        if (
            set(positions) - self.trades.keys()
            or evidence["trades"].keys() != self.trades.keys()
            or evidence["funding"].keys() - self.trades.keys()
            or any("sessionNet" not in item for item in totals)
        ):
            return "逐笔成交、手续费、资金费或净仓未对齐"

        def total(key):
            return sum((D(item[key]) for item in totals), D(0))

        for field, key in (("tradingFees", "actualFees"), ("fundingTotal", "actualFunding")):
            if account.get(field) is not None and total(key) != D(account[field]):
                return "逐币明细与账单合计不符"
        for key in PROFIT:
            account[key] = text(total(key))
        if account.get("changeAmount") is not None and account.get("netTransfers") is not None:
            account["attributionGap"] = text(
                D(account["changeAmount"]) - D(account["netTransfers"]) - total("sessionNet")
            )
        if not all("stressExitNet" in item for item in totals):
            return "缺少合约面值或标记价，无法估算退出成本"
        for key in ESTIMATES:
            account[key] = text(total(key))
        if "attributionGap" not in account:
            return "缺少权益变动基准或净转入金额"
        return None

    @staticmethod
    def _symbol(symbol, rows, pos, proof, item, leg):
        bills = proof["trades"].get(symbol, {})
        if bills.keys() != rows.keys() or symbol in proof["bad"]:
            return
        gross = fee = net = current_fee = current_pnl = D(0)
        opened = None
        for key, (oid, side, at, qty, px, cost, ccy, pnl, reduce) in sorted(
            rows.items(), key=lambda x: (int(x[1][2]), int(x[0]))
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
                opened = int(at)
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
            pos.update(
                currentGross=text(current_pnl),
                currentNet=text(unrealized + cumulative),
                sessionNet=text(realized + unrealized),
            )
        item.update(
            sessionNet=text(realized + unrealized),
            unrealized=text(unrealized),
            grossRealized=text(gross),
            actualFees=text(fee),
            actualFunding=text(paid),
            netRealized=text(realized),
        )

        notional = D(0)
        if pos:
            pos["unrealized"] = text(unrealized)
            if not leg or not leg.get("face"):
                return
            notional = (
                abs(net) * number(pos["markPx"], positive=True) * number(leg["face"], positive=True)
            )
        # 公开压力情景，按标记价名义额扣估算费用和退出偏差。绝不改写实际净额。
        estimates = {
            "exitEstimate": text(notional * EXIT_FEE),
            "exitImpactEstimate": text(notional * EXIT_SLIP),
            "stressExitNet": text(realized + unrealized - notional * (EXIT_FEE + EXIT_SLIP)),
        }
        item.update(estimates)
        if pos:
            pos.update(estimates)
