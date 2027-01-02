"""独立方向引擎。只消费当场已登记的整组预测，成交状态只来自原模拟账本。"""

from collections import Counter
from copy import deepcopy
from decimal import ROUND_CEILING, localcontext
from decimal import Decimal as D

from . import demo_portfolio as portfolio
from .abi.contracts import OPEN, Capability, Prediction
from .abi.forecast_group import REVIEW, ForecastGroup
from .abi.pair_inputs import CONTRACT, valid
from .abi.pair_review import Journal, Leg
from .abi.runtime import Round, Snapshot
from .demo_experiment_risk import _limit
from .demo_session_orders import QUOTE_MS, amount, intent
from .flow_orders import EXPIRED, INVALID, UNSAFE, Orders, _row, known_cost, number
from .risk.sizing import affordable_lots
from .strategies.contract import encode
from .strategies.intent import BUFFER, IMPACT
from .updates.payload import require, sha


def journal(book):
    legs = []
    for symbol, row in sorted(book.items()):
        held = row.get("holding")
        require(
            held
            and held["instId"] == symbol
            and not any(
                row.get(k)
                for k in ("pending", "issue", "residualExit", "exitBlocked", "provisional")
            ),
            INVALID,
        )
        legs.append(Leg(symbol, symbol, number(held["net"], signed=True)))
    return Journal(tuple(legs))


def inputs(material, module, forecast, prior, now, committed):
    t = forecast.target_ms
    _, model, weights, _ = material.entries
    binding = material.binding
    synthetic = all(x.receipt.synthetic for x in forecast.groups)
    cap = Capability(
        model["artifactSha256"],
        model["version"],
        REVIEW,
        module.native,
        (),
        max(binding.first, module.first),
        min(binding.until, module.until),
        "offline" if synthetic else binding.scope,
        OPEN,
    )
    context = [material.digest, binding.digests, t, forecast.input_sha256]
    require(
        forecast.groups
        and forecast.selection == binding.digests
        and forecast.manifest_sha256 == material.digest
        and forecast.journal_pin == sha(prior.checkpoint())
        and binding.scope == "okx-demo"
        and forecast.risk.anchors.input_sha256 == sha(encode(context))
        and committed < t
        and cap.first <= t
        and t + REVIEW.step < cap.until,
        INVALID,
    )
    units = {k: v for fields in CONTRACT.values() for k, v in fields.items()}
    aux = [forecast.selection, forecast.input_sha256, t, forecast.journal_pin]
    require(
        sha(encode([aux, units, [sorted(row.items()) for row in forecast.auxiliary]]))
        == forecast.auxiliary_sha256,
        INVALID,
    )
    result = {}
    last = ""
    for group, row in zip(forecast.groups, forecast.auxiliary, strict=True):
        r = group.receipt
        symbol = r.symbol
        require(
            type(group) is ForecastGroup
            and group.spec == forecast.groups[0].spec
            and group.spec.model_sha256 == cap.digest
            and group.spec.model_version == cap.version
            and group.spec.weight_sha256 == weights["artifactSha256"]
            and group.spec.source_scope == binding.scope
            and r.synthetic == synthetic
            and r.input_sha256 == forecast.input_sha256
            and r.received_ms <= committed
            and last < symbol == row["symbol"]
            and row.keys() == units.keys() | {"symbol"}
            and all(valid(row[k], unit) for k, unit in units.items()),
            INVALID,
        )
        last = symbol
        head = group.require_current(target_ms=t, now_ms=now, uncertainty_ms=r.uncertainty_ms)[0]
        mode = cap.route(symbol, t)
        p = Prediction(
            cap.digest,
            cap.version,
            symbol,
            head.horizon_seconds,
            t,
            r.cutoff_ms,
            r.issued_ms,
            group.expires_ms,
            mode,
            "native-demo" if mode == "native" else "unvalidated-transfer",
            cap.scope,
            head.probability,
            head.up,
            D(head.decision_score),
            head.mean_bps,
            head.q05_bps,
            head.q50_bps,
            head.q95_bps,
            head.direction_source,
            head.mean_source,
            head.quantile_sources,
        )
        result[symbol] = (p.check(cap, symbol, t), row)
    return cap, result


def entry_depth(q, side):
    # 这里只冻结入场量。二次定价按限价内入场量及保护范围内退出量取小。
    return q.ask_units if side > 0 else q.bid_units


def _execution_cost(ongoing, fee, spread, slip, side, price, mark):
    # 单侧偏离已含半价差。使用实际 IOC 限价兜底，首筛和复价均预留五基点手续费。
    with localcontext() as ctx:
        ctx.prec = 80
        fee = max(D(5), fee)
        drag = max(D(0), (price - mark) * side) * 10000 / mark
        one = max(fee + max(spread / 2 + IMPACT, slip), drag + fee * price / mark)
        return (ongoing + BUFFER + 2 * one).quantize(D("1e-16"), rounding=ROUND_CEILING)


def repriced_cost(ongoing, fee, spread, slip, order):
    return _execution_cost(
        ongoing, fee, spread, slip, order.side, order.price, order.signal.terms.mark
    )


def tradable(pool, market, extra, sent, counts, tape=None):
    """每轮由新鲜交集生成策略输入，不改变原预测、观察样本和持仓。"""
    selected = {}
    for name, item in pool.items():
        if name in sent:
            continue
        if name not in market:
            counts["合约·目录或报价缺失"] += 1
        elif not known_cost(extra.get(name)):
            counts["合约·费用缺失"] += 1
        elif item[1]["exit_risk"] is None:
            counts["合约·退出风险未知"] += 1
        elif tape is not None and name not in tape:
            counts["合约·复评行情缺失"] += 1
        else:
            selected[name] = item
    counts["策略·交集候选"] = len(selected)
    return selected


def costs(p, row, q, extra, now, notional):
    require(
        q.symbol == p.symbol
        and 0 <= now - q.at_ms < QUOTE_MS
        and row["exit_risk"] is not None
        and known_cost(extra),
        UNSAFE,
    )
    capacity = min(
        D(str(row[k])) for k in ("c31_usdt", "capacity_q10_usdt_0", "capacity_q10_usdt_5", "q15")
    )
    tail = max(D(0), -p.q05 if p.mean > 0 else p.q95)
    ongoing = tail * D(str(max(row["exit_risk"], row["tail_any"]))) + extra
    unit = q.face * q.mark
    size = affordable_lots(notional, unit, q.lot)
    require(q.minimum <= size <= entry_depth(q, p.mean) and size * unit <= capacity, UNSAFE)
    side = 1 if p.mean > 0 else -1
    edge = q.ask if side > 0 else q.bid
    price = _limit(edge, side, q.tick)
    spread = (q.ask - q.bid) * 10000 / q.mark
    slip = abs(edge - q.mark) * 10000 / q.mark
    total = _execution_cost(ongoing, q.fee_bps, spread, slip, side, price, q.mark)
    return ongoing, total, capacity


class Directional(Orders):
    group_size = 1
    exact = False
    journal = staticmethod(journal)

    def residual(self, session, account):
        return ()

    def review_remaining(self, session, account, before, due, target):
        """仅检查本轮其他原仓，不进入报单、补位或加仓路径。"""
        f = self.run.market.published
        try:
            require(
                self.run.bounded
                and f
                and f.target_ms == target
                and target > self._last
                and not self.plan
                and not session._state.get("fullBudget")
                and f.journal_pin == sha(journal(before).checkpoint()),
                INVALID,
            )

            def check():
                now = self._clock(target)
                closing = portfolio.local_exits(
                    account,
                    before,
                    session._state["book"],
                    now,
                    limit=self.run.seats,
                    session_id=session._journal.session_id,
                    strategy=self.run,
                )
                require(
                    set(due).isdisjoint(closing)
                    and set(due) <= before.keys()
                    and type(account.read_at_ms) is type(account.read_span_ms) is int
                    and 0 <= account.read_span_ms < QUOTE_MS
                    and 0 <= now - account.read_at_ms < QUOTE_MS,
                    INVALID,
                )
                return closing

            closing = check()
            extra = self.run.market.additional_bps
            market = self._market(session, account, f, extra)
            require(check() == closing, INVALID)
            # 只缩小行情候选集。原预测摘要、风险预占与方向均基于同一完整原账本。
            held = {s: q for s, q in market.items() if s in before and s not in closing}
            exits, _ = self._round(session, account, before, f, held, extra, review_only=True)
            return exits
        except (ArithmeticError, ValueError, TypeError, KeyError) as exc:
            if getattr(exc, "unknown", False) or self.run.api._unknown:
                raise
            return None
        finally:
            if f and self._last == target:
                self.done = True

    def _round(self, session, account, book, f, market, extra, *, review_only=False):
        run = self.run
        now = self._clock(f.target_ms)
        prior = journal(book)
        w = getattr(run, "exploration", None)
        bounded = getattr(run, "bounded", None)
        require(
            (run._review_ready(session) if review_only else run._ready(session))
            and set(account.positions) == set(book)
            and run.market.published is f
            and run.market.additional_bps == extra,
            INVALID,
        )
        if review_only:
            require(bounded and market.keys() <= book.keys(), INVALID)
            equity = account.balance.equity
        else:
            equity = self._inventory(account, book, prior, market, now).equity
        if self._last != f.target_ms:
            require(f.target_ms > self._last and f.journal_pin == sha(prior.checkpoint()), INVALID)
            committed = run.market.take_group(f)
            self.cap, self.pool = inputs(run.market.materials, run.module, f, prior, now, committed)
            require(
                self.cap.scope == "okx-demo"
                or ((w or bounded) and self.cap.scope == "offline" and run.api.isolated_pair(run)),
                INVALID,
            )
            self.frozen_forecast = f
            self.frozen_fees = extra.copy()
            self._last = f.target_ms
            self.committed = committed
            self.original = {x.symbol: x.units for x in prior.positions}
            self.sent = {}
            self.attempts = set()
            self.refusals = Counter()
            self.last_refusal = ""
            self.frozen_plan = None
            self.done = False
        require(self.frozen_forecast is f and self.frozen_fees == extra, INVALID)
        require(all(account.positions[k].mark > 0 for k in book), INVALID)
        positions = {}
        for leg in prior.positions:
            name = leg.symbol
            if (w or bounded) and name in self.sent:
                client, units = self.sent[name]
                held = book[name]["holding"]
                base = self.original.get(name, 0)
                require(
                    leg.units == base
                    or (
                        held.get("lastClient", held["clOrdId"]) == client
                        and (leg.units - base) * units > 0
                        and abs(leg.units - base) <= abs(units)
                    ),
                    INVALID,
                )
            elif name in self.original:
                require(leg.units == self.original[name], INVALID)
            else:
                client, units = self.sent[name]
                require(book[name]["holding"]["clOrdId"] == client and leg.units == units, INVALID)
            if (w or bounded) and name not in market:
                positions[name] = 1 if leg.units > 0 else -1
                continue
            q = market[name]
            positions[name] = (1 if leg.units > 0 else -1) * max(
                1, int(abs(leg.units) * q.face * q.mark * 10000 / equity)
            )
        require(
            set(positions) == self.original.keys() | self.sent.keys()
            or (w or bounded)
            and self.original.keys() <= positions.keys() <= self.original.keys() | self.sent.keys(),
            INVALID,
        )
        if bounded:
            from .flow_bounded import evaluate as fixed_round

            counts = Counter()
            r = fixed_round(self, account, book, market, extra, now, positions, counts)
        elif w:
            from .flow_inventory import evaluate

            counts = Counter()
            r = evaluate(self, account, book, market, extra, now, positions, counts)
        else:
            counts = Counter()
            selected = tradable(self.pool, market, extra, self.sent, counts)
            r = Round(Snapshot(self.cap, run.rule, run.seats), self._last, selected)
            self.cost = {}
            for name, (p, row) in selected.items():
                nominal = equity * abs(positions.get(name, run.rule.targetBps)) / 10000
                try:
                    ongoing, total, limit = costs(p, row, market[name], extra[name], now, nominal)
                except ValueError:
                    counts["合约·容量或成本不符"] += 1
                    continue
                cost = (ongoing if name in positions else total).quantize(
                    D("1e-16"), rounding=ROUND_CEILING
                )
                i = r.register(name, p, self.committed, positions, cost)
                self.cost[name] = (ongoing, limit)
                counts[
                    {"enter": "可新增", "exit": "退出", "hold": "续持", "skip": "未达到开仓条件"}[
                        i.action
                    ]
                ] += 1
        exits = []
        for name in self.original:
            if w and name in self.sent:
                continue
            if name not in r.decisions:
                exits.append(name)
                continue
            i = r.decisions[name].intent
            if i.action != "add":
                r.consume(name, i, now, positions, verified=True, scope=self.cap.scope)
            if i.action == "exit":
                exits.append(name)
        names = [s for s in r.ranked() if s not in self.attempts]
        if w:
            names = [s for s in self.caps if s not in self.attempts]
        possible = not review_only and names and (w or len(book) < run.seats) and not exits
        self.screen = self.quote_counts | dict(counts)
        run.market._show(
            screenTarget=self._last,
            screenCounts=self.screen | dict(self.refusals),
            decisionTarget=self._last,
            decision="EXIT" if exits else "OPEN" if possible else "HOLD" if book else "FLAT",
            decisionReason="独立多空复评完成"
            if exits or possible or book
            else self.last_refusal or "没有覆盖成本和风险的方向信号",
        )
        self.done = not possible or bool(exits)
        if w and not exits and any(x["holding"]["exitAt"] <= self._last for x in book.values()):
            self.done = False
        self.round = r
        return tuple(exits), names if possible else []

    def step(self, session, account, *, additional_bps):
        f = self.run.market.published
        if not f or not self.run._ready(session):
            return None
        if self._last == f.target_ms and getattr(self, "done", False):
            return None
        book = session._state.get("book", {})
        name = None
        api = self.run.api
        self._cost_trace = ""
        api._entry_stage = "报价筛选"
        try:
            market = self._market(session, account, f, additional_bps)
            api._entry_stage = "组合复评"
            exits, names = self._round(session, account, book, f, market, additional_bps)
            if (
                exits
                or not names
                or any(x["holding"]["exitAt"] <= f.target_ms for x in book.values())
            ):
                return exits
            name = names[0]
            self.attempts.add(name)
            if getattr(self.run, "bounded", None):
                d = self.round.decisions[name]
                self._cost_trace = (
                    f"首筛 {d.cost:.4f}，复价成本未计算，首筛净收益 {abs(d.prediction.mean) - d.cost:.4f}，"
                    f"下限 {-self.run.bounded.loss_bps} bp"
                )
            api._entry_stage = "持仓核验"
            side = self.round.decisions[name].intent.target_bps
            q = market[name]
            row = _row(Leg(name, name, D(1 if side > 0 else -1)), q, f.target_ms)
            portfolio.validate(
                account, book, self._clock(f.target_ms), limit=self.run.seats, strategy=self.run
            )
            self._armed = (session, deepcopy(book), row.copy(), q, account.read_at_ms)
            self._priced = False
            api._entry_stage = "会话与规格"
            order, quote = self.run.api.short_horizon_order(account, row, book)
            require(self._armed is None and self._priced, INVALID)
        except (ArithmeticError, ValueError, TypeError, KeyError) as exc:
            self._armed = None
            api.discard_entry()
            self._refused(session, f.target_ms, name, exc)
            if getattr(exc, "unknown", False) or api._unknown:
                raise
            return None
        pending = intent(
            order, row["decisionId"], order.signal.terms.mark, session._journal.session_id
        )
        pending.update(exitAt=f.target_ms + REVIEW.step, entryUntil=f.target_ms + 60000)
        self.sent[name] = (order.client_id, order.quantity * order.side)
        meta = {}
        if getattr(self.run, "exploration", None):
            w = self.run.exploration
            meta = {"inventoryPin": w.pin, "lastIncrease": f.target_ms, "adds": 0}
            if name in book:
                leg = book[name]
                pending["increase"] = {
                    "pin": w.pin,
                    "client": leg["holding"]["clOrdId"],
                    "net": leg["holding"]["net"],
                    "priorReserve": leg["reserve"],
                    "adds": leg.get("adds", 0),
                    "lastIncrease": leg["lastIncrease"],
                }
                meta["adds"] = leg.get("adds", 0) + 1
                reserve = {
                    key: amount(D(value) + D(leg["reserve"][key]))
                    for key, value in pending["reserve"].items()
                }
        skipped = session._submit(
            pending,
            **self.run.api.sizing,
            quote_ms=quote,
            exitBlocked=False,
            cooldown=f.target_ms + REVIEW.step,
            leverage=order.leverage,
            face=amount(order.signal.instrument.contract_value),
            reserve=reserve if "increase" in pending else pending["reserve"],
            **meta,
            direction=row["side"],
            quantity=pending["body"]["sz"],
            filled="0",
            report="intent",
        )
        if not skipped:
            self.run.entered += 1
        elif getattr(self.run, "exploration", None) or getattr(self.run, "bounded", None):
            self.sent.pop(name, None)
        return ()

    def _refused(self, session, target, name, exc):
        from . import demo_fault
        from .demo_experiment_risk import STALE
        from .okx.entry_checks import CHECKS

        api = self.run.api
        stage = api._entry_stage
        fault = demo_fault.details(exc, "risk", session._now())
        reason = demo_fault.CHECKS.get(fault["faultCheck"]) or demo_fault.KINDS[fault["faultKind"]]
        if isinstance(exc, portfolio.PortfolioCheck):
            prefix = "entry_" if stage == "组合预算" else "held_"
            reason = CHECKS.get(prefix + (exc.constraint or exc.code), portfolio.UNVERIFIED)
        elif getattr(exc, "price_drift", False):
            reason = "标记价偏离预测基准"
        elif str(exc) == STALE:
            reason = "盘口时效、深度或价差不符"
        elif str(exc) == EXPIRED:
            reason = "已过报价或签发窗口"
        elif stage == "逐仓杠杆":
            allowed = getattr(getattr(self.run, "bounded", None), "levels", (1,))
            reason = "签名要求 " + "、".join(map(str, allowed)) + " 倍逐仓"
        elif stage == "意图授权":
            reason = "开仓动作或签名摘要不符"
        elif stage == "净收益复核":
            reason = "扣费后低于签名下限"
        elif stage == "合约与定价":
            limit = api.sizing.get("sizeReason")
            constraints = {
                "exchange": "交易所限额",
                "tier": "仓位档位",
                "budget": "分席预算",
                "exposure": "冻结额度",
                "depth": "入场深度",
                "exitDepth": "退出深度",
                "risk": "风险预算",
                "available": "可用资金",
                "margin": "保证金",
                "lot": "数量步长",
            }
            if api.sizing.get("plannedQty") == "0" and limit in constraints:
                reason = "不足最小张数 · " + constraints[limit]
                if limit == "exposure":
                    reason = "不足最小张数 · " + {
                        "cash": "复价后冻结金额不足",
                        "units": "冻结张数不足",
                        "budget": "当前名义预算不足",
                    }.get(api.sizing.get("entryShortfall"), constraints[limit])
            elif str(exc) == "单侧费率超过五基点，未提交。":
                reason = "单侧费率超过五基点"
            elif fault["faultEndpoint"] != "LOCAL":
                reason += " · " + fault["faultEndpoint"]
        label = f"{stage} · {reason}"
        message = f"{name or '本轮'} · {label}"
        if stage == "逐仓杠杆" and getattr(exc, "actual_leverage", None):
            message += f" · 当前 {exc.actual_leverage} 倍"
        if name and self._cost_trace:
            message += " · " + self._cost_trace
        if getattr(self, "_refusal_target", None) != target:
            self._refusal_target = target
            self._logged = set()
        if name:
            self.last_refusal = message
            self.refusals["未提交·" + label] += 1
            self.run.market._show(screenCounts=self.screen | dict(self.refusals))
        if name not in self._logged:
            self._logged.add(name)
            session._save(
                {
                    "kind": "risk",
                    "reason": message,
                    "targetStart": target,
                    **({"instId": name} if name else {}),
                }
            )
        self.run.market._show(decisionTarget=target, decisionReason=message)
        session._view.update(
            experimentStatus=message, pairDecisionReason=message, pairDecisionTarget=target
        )
        if (
            name
            and getattr(self.run, "exploration", None)
            and self.frozen_plan.keys() <= self.attempts
        ):
            self.done = True

    def preflight(self, row, at, occupied):
        require(self._armed is not None, INVALID)
        session, book, expected, q, stamp = self._armed
        now = self._clock(self._last)
        # 定价成功后只用已复核的最新报价。原账户快照与首轮盘口
        # 已在首次核验时通过；发送前仍由适配器重取全账户及保护。
        if self._priced:
            require(0 <= now - self._priced_at < QUOTE_MS, EXPIRED)
        else:
            require(0 <= now - stamp < QUOTE_MS and 0 <= now - q.at_ms < QUOTE_MS, EXPIRED)
        require(
            self.run._ready(session)
            and row == expected
            and book == occupied == session._state.get("book", {}),
            INVALID,
        )
        i = self.round.decisions[q.symbol].intent
        self.round.validate(q.symbol, i, at, book, verified=True, scope=self.cap.scope)
        require(
            i.action == ("add" if q.symbol in book else "enter") and row["side"] == i.side, INVALID
        )
        return i.side

    def recheck(self, row, order, sizing):
        _, _, expected, q, _ = self._armed
        now = self._clock(self._last)
        fee, spread, slip = (
            number(sizing[k]) for k in ("entryFeeBps", "entrySpreadBps", "entrySlipBps")
        )
        d = self.round.decisions[q.symbol]
        ongoing, capacity = self.cost[q.symbol]
        self.run.api._entry_stage = "二次报价时效"
        require(0 <= now - sizing["entryQuoteAt"] < QUOTE_MS, EXPIRED)
        self.run.api._entry_stage = "冻结容量"
        require(order.reservation.notional <= capacity, UNSAFE)
        self.run.api._entry_stage = "张数与步长"
        require(
            row == expected
            and order.symbol == q.symbol
            and order.side * d.intent.target_bps > 0
            and order.ioc
            and not order.reduce_only
            and not self._priced
            and fee <= 5
            and q.minimum <= order.quantity <= entry_depth(q, order.side)
            and order.quantity % q.lot == 0,
            UNSAFE,
        )
        self.run.api._entry_stage = "二次成本"
        cost = repriced_cost(ongoing, fee, spread, slip, order)
        bounded = getattr(self.run, "bounded", None)
        w = getattr(self.run, "exploration", None) or bounded
        if w:
            net = abs(d.prediction.mean) - max(d.cost, cost)
            self._cost_trace = (
                f"首筛 {d.cost:.4f}，复价 {cost:.4f}，净收益 {net:.4f}，下限 {-w.loss_bps} bp"
            )
            if bounded:
                self.run.api._entry_stage = "逐仓杠杆"
                require(type(order.leverage) is int and order.leverage in bounded.levels, UNSAFE)
                self.run.api._entry_stage = "意图授权"
                require(d.intent.action == "enter" and d.intent.strategy == w.pin, UNSAFE)
            self.run.api._entry_stage = "净收益复核"
            require(net >= -w.loss_bps, UNSAFE)
            sizing.update(estimatedCostBps=amount(max(d.cost, cost)), estimatedNetBps=amount(net))
            if d.intent.action == "add":
                self.run.api._entry_stage = "增持保护"
                prior = self._armed[1][q.symbol]
                require(
                    order.quantity <= abs(D(prior["holding"]["net"]))
                    and order.leverage == prior["leverage"]
                    and D(prior["face"]) == q.face
                    and order.side * (order.signal.backup - D(prior["holding"]["backup"])) >= 0
                    and order.side * (order.signal.normal - D(prior["holding"]["normal"])) >= 0,
                    UNSAFE,
                )
        else:
            require(self.run.rule.recheck(d.prediction, max(d.cost, cost)), UNSAFE)
        self._priced_at = sizing["entryQuoteAt"]
        self._priced = True

    def consume(self, row, at, occupied):
        side = self.preflight(row, at, occupied)
        require(self._priced, INVALID)
        name = row["instId"]
        self.round.consume(
            name,
            self.round.decisions[name].intent,
            at,
            occupied,
            verified=True,
            scope=self.cap.scope,
        )
        self._armed = None
        return side
