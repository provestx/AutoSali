"""正式模拟配对适配。只以原会话账本和最新已核实专户为准，预演的票据不入账。"""

from collections import Counter
from copy import deepcopy
from dataclasses import replace
from decimal import ROUND_CEILING, Context, localcontext
from decimal import Decimal as D
from uuid import uuid4

from . import demo_portfolio as portfolio
from .abi import flow_runtime
from .abi.forecast_group import REVIEW
from .abi.pair_cycle import Frame, priced
from .abi.pair_review import Inventory, Journal, Leg, Limits, PairIntent, Quote, review
from .demo_experiment_risk import IOC
from .demo_session_orders import QUOTE_MS, amount, intent
from .demo_three import BAR
from .okx.wire import Endpoint, Rejected, number, objects, timestamp
from .strategies.pair_net import PairNet
from .updates.payload import require

INVALID = "交易计划、成交、保护或持仓尚未确认"
EXPIRED = "交易时间、持仓或报价已失效"
UNSAFE = "两腿当前可执行量或扣费后优势不足"


def _quote(row, product, at):
    if row.get("instType") != "SWAP":
        raise Rejected("合约类型不符")
    stamp = timestamp(row.get("ts"))
    require(at >= stamp, "报价时间超前")
    require(at - stamp < QUOTE_MS, "报价过期")
    try:
        bid, ask = (number(row.get(k), positive=True) for k in ("bidPx", "askPx"))
    except Rejected:
        raise Rejected("买卖价无效") from None
    try:
        buys, sells = (number(row.get(k), positive=True) for k in ("bidSz", "askSz"))
    except Rejected:
        raise Rejected("首档深度无效") from None
    mid = (bid + ask) / 2
    require(bid < ask, "盘口倒挂或锁定")
    require((ask - bid) * 10000 <= 10 * mid, "价差超过10基点")
    require(not (bid % product.tick or ask % product.tick), "价格档位不符")
    require(not (buys % product.lot or sells % product.lot), "数量步长不符")
    return Quote(
        row["instId"],
        product.contract_value,
        product.lot,
        product.minimum,
        product.tick,
        mid,
        bid,
        ask,
        buys,
        sells,
        D(5),
        IOC * 10000,
        stamp,
    )


def quotes(reader, products, *, required=frozenset(), deadline=None, report=None):
    """每次只使用一份实际报价。仅在持仓、计划或不足两份报价遇到缺行、过期时补读一次。"""
    if not products:
        return ()
    if report is None:
        report = {}
    previous = set()
    for attempt in range(2):
        report["reads"] = attempt + 1
        rows = objects(reader.get(Endpoint.TICKERS, instType="SWAP"))
        at = reader.server_ms()
        unique = {}
        for row in rows:
            name = row.get("instId")
            if isinstance(name, str) and name in products:
                unique[name] = row if name not in unique else None
        market, missing = {}, {}
        for name, product in products.items():
            if name not in unique:
                missing[name] = "缺少报价"
            elif unique[name] is None:
                missing[name] = "报价重复"
            else:
                try:
                    market[name] = _quote(unique[name], product, at)
                except Rejected as exc:
                    missing[name] = str(exc)
                except ArithmeticError:
                    missing[name] = "报价精度异常"
        retry = {name for name, why in missing.items() if why in ("报价过期", "缺少报价")}
        if (
            attempt
            or not retry
            or deadline is None
            or at + 1000 >= deadline
            or (not required.intersection(retry) and len(market) >= 2)
        ):
            report.setdefault("issues", {}).update(missing)
            if attempt:
                report["recovered"] = previous & market.keys()
            return tuple(market.values())
        previous = retry


def known_cost(cost):
    return (
        type(cost) is D
        and cost.is_finite()
        and 0 <= cost < 10000
        and cost.as_tuple().exponent >= -24
    )


def _quote_counts(report, forecast, held, extra, planned):
    # 仅解释报价覆盖，不改变策略传入的名单或附加成本。
    names = {g.receipt.symbol for g in forecast.groups}
    signals = set()
    for row in forecast.auxiliary:
        cost = extra.get(row["symbol"])
        if row["exit_risk"] is not None and known_cost(cost):
            signals.add(row["symbol"])
    hedge = {row["symbol"] for row in forecast.auxiliary if row.get("hedge") is True}
    counts = {
        "报价读取次数": report.get("reads", 0),
        "对冲标记·预测总数": len(hedge),
        "对冲标记·风险及成本已知": len(hedge & signals),
        "对冲标记·风险成本及报价齐全": len((hedge & signals) - report["issues"].keys()),
    }
    if "eligible" in report:
        counts["预测·目录交集"] = len(names & report["eligible"])
    if "recovered" in report:
        counts["补读恢复"] = len(report["recovered"] - report["issues"].keys())
    for label, scope in (
        ("预测", names),
        ("持仓", set(held)),
        ("待复核", planned),
        ("风险及成本已知", signals),
    ):
        issues = report["issues"]
        gaps = Counter(issues[k] for k in scope & issues.keys())
        counts[label + "·总数"] = len(scope)
        counts[label + "·有效报价"] = len(scope) - sum(gaps.values())
        counts.update({label + "·" + k: v for k, v in gaps.items()})
    return counts


def _leg(name, row):
    held = row.get("holding")
    require(
        held
        and held["instId"] == name
        and not any(
            row.get(k) for k in ("pending", "issue", "residualExit", "exitBlocked", "provisional")
        ),
        INVALID,
    )
    units = number(held["net"], signed=True)
    require(units and units == number(row.get("pairUnits"), signed=True), INVALID)
    return Leg(row.get("pairGroup"), name, units)


def _complete(legs):
    return len(legs) == 2 and legs[0].units * legs[1].units < 0


def journal(book):
    """用于预测绑定的投影。未决、单腿和部分成交保留在原账，不可伪装成空仓。"""
    legs = tuple(_leg(s, book[s]) for s in sorted(book))
    for group in {p.group for p in legs}:
        require(_complete([p for p in legs if p.group == group]), INVALID)
    return Journal(legs)


def _row(leg, quote, t):
    return {
        "instId": leg.symbol,
        "side": "long" if leg.units > 0 else "short",
        "units": amount(leg.units),
        "referencePx": amount(quote.mark),
        "decisionId": uuid4().hex,
        "targetStart": t,
        "targetEnd": t + REVIEW.step,
    }


class Orders:
    """每次最多尝试一腿。续接须同时持有本进程原预测、已登记计划与精确首腿终态。"""

    exact=True
    group_size=2
    journal=staticmethod(journal)

    def __init__(self, run):
        self.run = run
        # 签名上限之内再给双腿分时波动和账户权益变动预留 2 bp。
        cap = min(398, run.rule.targetBps)
        self.limits = Limits(run.seats, cap, cap * run.seats, QUOTE_MS - 1, REVIEW.step)
        self.plan = self.forecast = self.prior = self.extra = None
        self._armed = None
        self._last = 0

    def _clock(self, target):
        now, u = self.run.market.clock()
        require(
            type(now) is type(u) is int
            and 0 <= u <= 1001
            and target <= now - u
            and now + u < target + BAR
            and self.run.market.funding_window_ms == (target, target + REVIEW.step),
            EXPIRED,
        )
        return now

    def _forget(self, session, reason):
        self.plan = self.forecast = self.prior = self._armed = self.extra = None
        if session._state.get("flowPair"):
            session._save({"kind": "risk", "reason": reason}, flowPair=None)

    def _matches(self, session):
        return (
            self.plan
            and session._state.get("flowPair") == self.plan
            and self.plan["session"] == session._journal.session_id
            and self.run._ready(session)
        )

    def _first(self, session, leg, held):
        if not (self._matches(session) and self.plan["attempted"] == 1):
            return False
        row = self.plan["legs"][0]
        self._clock(self.plan["target"])
        return (
            leg.group == self.plan["group"]
            and leg.symbol == row["instId"]
            and leg.units == number(row["units"], signed=True)
            and held["decisionId"] == row["decisionId"]
            and held["clOrdId"] == self.plan["client"]
        )

    def residual(self, session, account):
        """未决只查原号。失去同组另一腿、少成交或重启后，只移交实际已确认的余仓。"""
        book = session._state.get("book", {})
        groups = {}
        for name, row in book.items():
            groups.setdefault(row.get("pairGroup"), []).append(name)
        exits = []
        continuing = False
        for names in groups.values():
            if any(book[s].get("pending") for s in names):
                continue
            try:
                legs = tuple(_leg(s, book[s]) for s in names)
                if _complete(legs):
                    continue
                if len(legs) == 1 and self._first(session, legs[0], book[names[0]]["holding"]):
                    continuing = True
                    continue
            except (Rejected, KeyError, ArithmeticError):
                pass
            for s in names:
                held = book[s].get("holding")
                pos = account.positions.get(s)
                if (
                    held
                    and pos
                    and not book[s].get("exitBlocked")
                    and pos.net == number(held["net"], signed=True)
                    and pos.average == number(held["average"], positive=True)
                ):
                    exits.append(s)
        # 到期旧组已续期、尚未提交首腿时允许下一次完整专户读取后继续。
        if (
            session._state.get("flowPair")
            and not session._state.get("pending")
            and not continuing
            and not (
                self.plan
                and self.plan["attempted"] == 0
                and not exits
                and self._matches(session)
                and session._now() < self.plan["target"] + BAR
            )
        ):
            self._forget(session, "本次计划已结束，不会重发委托。")
        return tuple(sorted(exits))

    def _inventory(self, account, book, original, market, now):
        _, exits = portfolio.maintenance(account, book, now, limit=self.run.seats, cash=self.run.settings.get("fullBudget",False))
        require(
            not exits
            and type(account.read_at_ms) is type(account.read_span_ms) is int
            and 0 <= account.read_span_ms < QUOTE_MS
            and 0 <= now - account.read_at_ms < QUOTE_MS,
            INVALID,
        )
        # 仅在 maintenance 独立核清全部实仓与逐仓保护后，投影同一已签发库存。
        return Inventory(
            original.positions,
            original.positions,
            frozenset(market),
            account.balance.equity,
            account.balance.available,
            account.read_at_ms,
            True,
            True,
            True,
        )

    def _market(self, session, account, forecast, extra):
        planned = {leg["instId"] for leg in self.plan["legs"]} if self.plan else set()
        required = set(account.positions) | planned
        names = required | {g.receipt.symbol for g in forecast.groups}
        deadline = min(account.read_at_ms + QUOTE_MS, forecast.target_ms + BAR)
        report = {"issues": {}}
        market = {}
        current = self.run.api.pair_quotes(names, required, deadline, report)
        now = self._clock(forecast.target_ms)
        for q in current:
            if not 0 <= now - q.at_ms < QUOTE_MS:
                report["issues"][q.symbol] = "决策时过期" if now >= q.at_ms else "决策时超前"
                continue
            if q.symbol in account.positions:
                q = replace(q, mark=account.positions[q.symbol].mark)
            if self.exact and (q.symbol not in account.positions or q.symbol in planned):
                # 复核第二腿时，首腿也按已冻结组的同一深度约束定价。
                # 逐腿预算按不利限价计算，预留与原生组合一致的波动余量。
                cap = account.balance.equity * self.limits.leg_bps / 10000
                depth = cap * portfolio.ENTRY_FACTOR / q.side(1)[2]
                depth = (depth // q.lot) * q.lot
                q = replace(q, bid_units=min(q.bid_units, depth), ask_units=min(q.ask_units, depth))
            market[q.symbol] = q
        self.quote_counts = _quote_counts(report, forecast, account.positions, extra, planned)
        session._view.update(pairQuoteTarget=forecast.target_ms, pairQuoteCounts=self.quote_counts)
        require(market, EXPIRED)
        return market

    def _decide(self, session, account, book, forecast, market, extra):
        t = forecast.target_ms
        now = self._clock(t)
        prior = journal(book)
        inventory = self._inventory(account, book, prior, market, now)
        require(
            t > self._last
            and forecast.groups
            and all(
                g.receipt.synthetic is False and g.receipt.input_sha256 == forecast.input_sha256
                for g in forecast.groups
            )
            and forecast.selection == self.run.binding.digests
            and forecast.manifest_sha256 == self.run.market.materials.digest
            and self.run.binding.valid(t)
            and self.run.binding.valid(t + REVIEW.step)
            and self.run.market.published is forecast,
            INVALID,
        )
        self._last = t
        result = self.run.market.decide(
            journal=prior,
            inventory=inventory,
            quotes=tuple(market.values()),
            limits=self.limits,
            additional_bps=extra,
            quote_counts=self.quote_counts,
        )
        self._clock(t)
        exits = getattr(result, "exit_symbols", ())
        if exits or result.action == "REDUCE_ONLY":
            return exits or tuple(c.leg.symbol for c in result.changes)
        if result.action != "OPEN":
            return () if result.action in ("RETAIN", "FLAT") else None
        legs = tuple(c.leg for c in result.changes)
        require(
            _complete(legs)
            and legs[0].group == legs[1].group
            and len(book) + 2 <= self.run.seats
            and len({p.symbol for p in legs} - book.keys()) == 2,
            INVALID,
        )
        plan = {
            "session": session._journal.session_id,
            "target": t,
            "input": forecast.input_sha256,
            "group": legs[0].group,
            "attempted": 0,
            "legs": [_row(p, market[p.symbol], t) for p in legs],
        }
        return plan, prior

    def step(self, session, account, *, additional_bps):
        if not self.run._ready(session):
            return None
        book = session._state.get("book", {})
        forecast = self.forecast or self.run.market.published
        if not forecast or (not self.plan and forecast.target_ms <= self._last):
            return None
        try:
            self._clock(forecast.target_ms)
            market = self._market(
                session, account, forecast, self.extra if self.plan else additional_bps
            )
            if not self.plan:
                result = self._decide(session, account, book, forecast, market, additional_bps)
                if not result or not isinstance(result[0], dict):
                    return result
        except (ArithmeticError, ValueError, TypeError, KeyError) as exc:
            return self._refuse(session, account, exc)
        if not self.plan:
            plan, prior = result
            session._save(
                {"kind": "risk", "reason": "本轮交易计划已记录，尚未提交委托。"},
                flowPair=deepcopy(plan),
            )
            self.plan, self.forecast, self.prior = plan, forecast, prior
            # 预测一次性消费后，保留本格已通过宿主窗口校验的费用上界。
            self.extra = additional_bps.copy()
            if any(r["holding"]["exitAt"] <= forecast.target_ms for r in book.values()):
                return ()
        try:
            order, quote, row = self._price(session, account, book, market, self.extra)
        except (ArithmeticError, ValueError, TypeError, KeyError) as exc:
            return self._refuse(session, account, exc)
        # 预检后出现落账、权限或提交异常，必须交还原会话处理，绝不能归为无成交。
        self._send(session, order, quote, row)
        return ()

    def _refuse(self, session, account, exc):
        self.run.api.discard_entry()
        if getattr(exc, "unknown", False):
            raise exc
        reason = str(exc) if isinstance(exc, Rejected) else INVALID
        session._view["experimentStatus"] = "本轮不开仓，" + reason
        self._forget(session, session._view["experimentStatus"])
        return self.residual(session, account) or None

    def _price(self, session, account, book, market, extra):
        require(self._matches(session) and self.plan["attempted"] < 2, INVALID)
        n = self.plan["attempted"]
        rest = dict(book)
        if n:
            first = self.plan["legs"][0]["instId"]
            record = rest.pop(first)
            require(self._first(session, _leg(first, record), record["holding"]), INVALID)
        require(journal(rest) == self.prior, INVALID)
        now = self._clock(self.plan["target"])
        portfolio.validate(account, book, now, limit=self.run.seats, strategy=self.run)
        inventory = self._inventory(account, book, self.prior, market, now)
        row = deepcopy(self.plan["legs"][n])
        self._armed = (session, deepcopy(book), row.copy(), inventory, market, extra.copy())
        self._priced = False
        try:
            order, quote = self.run.api.short_horizon_order(account, row, book)
            require(self._armed is None and self._priced, INVALID)
            return order, quote, row
        finally:
            self._armed = None

    def preflight(self, row, at, occupied):
        require(self._armed is not None, INVALID)
        session, book, expected, *_ = self._armed
        require(
            self._matches(session)
            and row == expected
            and book == occupied
            and book == session._state.get("book", {})
            and row["instId"] not in book
            and len(book) < self.run.seats
            and self.plan["target"] <= at < self.plan["target"] + BAR,
            INVALID,
        )
        self._clock(self.plan["target"])
        return row["side"]

    def units(self, row):
        require(self._armed is not None and row == self._armed[2], INVALID)
        return abs(number(row["units"], signed=True))

    def recheck(self, row, order, sizing):
        """按原库存重算同组同量。首腿实仓、保护和已占预算始终由全量专户另行核实。"""
        require(
            order.quantity == self.units(row)
            and order.symbol == row["instId"]
            and order.side * number(row["units"], signed=True) > 0
            and order.ioc
            and not order.reduce_only
            and not self._priced,
            INVALID,
        )
        _, book, _, inventory, market, extra = self._armed
        now = self._clock(self.plan["target"])
        fee, spread, slip = (
            number(sizing[k]) for k in ("entryFeeBps", "entrySpreadBps", "entrySlipBps")
        )
        require(fee <= 5 and 0 <= now - sizing["entryQuoteAt"] < QUOTE_MS, EXPIRED)
        revised = market.copy()
        for leg in self.plan["legs"]:
            name = leg["instId"]
            q = revised[name]
            units = number(leg["units"], signed=True)
            if name == order.symbol:
                q = replace(q, mark=order.signal.terms.mark)
                fill = order.price
            elif name in book:
                fill = number(book[name]["holding"]["average"], positive=True)
            else:
                fill = None
            # 首腿已付不利价差或本腿实际 IOC 上限超过首档估算时补足差额。
            if fill is not None:
                _, _, _, estimate = q.side(units)
                drag = max(D(0), (fill - q.mark) * (1 if units > 0 else -1))
                cost = (drag + fill * q.fee_bps / 10000) * 10000 / q.mark
                if name == order.symbol:
                    cost = max(cost, fee + spread + slip)
                extra[name] += max(D(0), cost - estimate * 10000 / (q.face * q.mark)).quantize(
                    D("1e-16"), rounding=ROUND_CEILING
                )
            revised[name] = q
        result = flow_runtime.decide(
            self.run.market.materials,
            self.forecast,
            journal=self.prior,
            inventory=inventory,
            quotes=tuple(revised.values()),
            limits=self.limits,
            now_ms=now,
            additional_bps=extra,
        )
        expected = {p["instId"]: number(p["units"], signed=True) for p in self.plan["legs"]}
        require(
            result.action == "OPEN"
            and not result.exit_symbols
            and len(result.changes) == 2
            and all(c.leg.group == self.plan["group"] for c in result.changes)
            and all(c.leg.units * expected.get(c.leg.symbol, 0) > 0 for c in result.changes),
            UNSAFE,
        )
        if {c.leg.symbol: c.leg.units for c in result.changes} != expected:
            # 尚未提交的一腿也不能随最新最优量单独增减。按原配比在最新库存上重新核价。
            self._fixed(expected, inventory, revised, extra, now)
        self._priced = True

    def _fixed(self, expected, inventory, market, extra, now):
        t = self.plan["target"]
        legs = tuple(Leg(self.plan["group"], s, u) for s, u in expected.items())
        decision = PairIntent(legs, t, t + REVIEW.step, t + BAR, "复核已落账两腿")
        frame = Frame(t, now, self.forecast.groups, inventory, tuple(market.values()), self.limits)
        result = review(
            self.prior,
            decision,
            inventory=inventory,
            limits=self.limits,
            quotes=frame.quotes,
            now_ms=now,
        )
        require(result.action == "OPEN" and tuple(c.leg for c in result.changes) == legs, UNSAFE)
        strategy = PairNet(
            self.run.market.materials.entries[3],
            selection=self.forecast.selection,
            journal=self.prior,
            auxiliary=self.forecast.auxiliary,
            auxiliary_sha256=self.forecast.auxiliary_sha256,
            additional_bps=extra,
        )
        with localcontext(Context(prec=192)):
            signals = strategy._signals(frame)
            for s, units in expected.items():
                require(abs(units) * market[s].mark * market[s].face <= signals[s].capacity, UNSAFE)
            value = strategy._value(frame, result.changes, signals, market)
        require(priced(result, frame, self.prior, lambda *_: value).action == "OPEN", UNSAFE)

    def consume(self, row, at, occupied):
        side = self.preflight(row, at, occupied)
        require(self._priced, INVALID)
        self._armed = None
        return side

    def _send(self, session, order, quote, row):
        require(self._matches(session), INVALID)
        t = self.plan["target"]
        pending = intent(
            order, row["decisionId"], order.signal.terms.mark, session._journal.session_id
        )
        pending.update(exitAt=t + REVIEW.step, entryUntil=t + BAR)
        plan = dict(self.plan, attempted=self.plan["attempted"] + 1, client=order.client_id)
        session._save(
            {
                "kind": "risk",
                "instId": order.symbol,
                "decisionId": row["decisionId"],
                "reason": "已检查当前合约，后续只查询原委托。",
            },
            flowPair=deepcopy(plan),
        )
        self.plan = plan
        skipped = session._submit(
            pending,
            **self.run.api.sizing,
            quote_ms=quote,
            exitBlocked=False,
            cooldown=t + REVIEW.step,
            leverage=order.leverage,
            face=amount(order.signal.instrument.contract_value),
            reserve=pending["reserve"],
            direction=row["side"],
            quantity=pending["body"]["sz"],
            filled="0",
            report="intent",
            pairGroup=plan["group"],
            pairTarget=t,
            pairUnits=row["units"],
        )
        if skipped:
            self._forget(session, "开仓检查未通过，不会补发委托。")
        else:
            self.run.entered += 1
