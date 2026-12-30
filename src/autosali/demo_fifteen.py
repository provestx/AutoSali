"""部署通道适配器。模型只读行情，策略只读预测与组合，宿主独占登记、核对和授权。"""

import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict
from decimal import Decimal
from itertools import batched
from uuid import uuid4

from . import demo_portfolio as portfolio
from . import demo_review as review
from . import demo_three_strategy as exploration
from .abi.bcd import forecast
from .abi.runtime import Round, Snapshot
from .demo_experiment_risk import TARGETS
from .demo_session_orders import QUOTE_MS
from .demo_target_market import Market, market_rows
from .okx.demo import DemoError
from .okx.demo_clock import ExchangeTime
from .settings import Rejected
from .strategies.intent import Policy
from .updates.payload import require, sha
from .updates.research_replay import MINUTE

MODEL = "ProvMO-15M"
STEP = 900_000
LEGACY = "d4750a9fe151a0496f0b2996e69e67d6d3f24b9b45f5cd46f2edc23f3bd452b3"
CONTRACT = sha(b"autosali.intent.v1/provmo.forecast.v1/okx-demo/isolated-net-no-add-reduce-only.v1")
# 旧客户端不发送复评选择，维持原版最小张数、同向续持。新授权不能跨周期复用。
SINGLE = sha(b"autosali.900.review.v1/single")
ROLLING = sha(b"autosali.900.review.v1/hold/max10")
DYNAMIC = sha(b"autosali.900.review.v1/dynamic/weak2/max10/post-flat")
STRICT = sha(b"autosali.900.review.v1/strict/weak2/max10/fees-spread-impact-buffer")
REVIEWS = (SINGLE, ROLLING, DYNAMIC, STRICT)
INVALID = "官方模拟部署、意图策略或本场授权未核实"
WAIT = "等待下一次预测，行情缺失或迟到不补单。"
LOCAL = (ValueError, ArithmeticError, OSError, TypeError, KeyError)


def options(mode, target):
    require(type(target) is int and target in (*TARGETS, exploration.FULL), INVALID)
    if mode is None:
        require(target == 0, INVALID)
        return {}
    require(mode in REVIEWS, INVALID)
    return {"reviewSha256": mode, **exploration.sizing_fields(target)}


def restore_policy(record, digest):
    entry = record["entry"]
    rule = Policy.parse(entry["rule"])
    config = record.get("options", {})
    require(isinstance(config, dict), INVALID)
    expected = options(config.get("reviewSha256"), exploration.target_of(config))
    require(
        config == expected
        and type(config.get("notionalPercent", 0)) is int
        and type(config.get("fullBudget", False)) is bool
        and rule.entry() == entry
        and record["model"] == digest
        and type(record["limit"]) is int
        and 1 <= record["limit"] <= rule.maxPositions,
        "原策略参数、模型或限额与快照不符",
    )
    return rule


def label(features, prior):
    seconds = prior["horizon_seconds"]
    rows = market_rows(features, prior["instId"], prior["targetEnd"], seconds // 60 + 1)
    require(rows[0]["open_ms"] + MINUTE == prior["targetStart"], INVALID)
    change = 10000 * (rows[-1]["close"] / rows[0]["close"] - 1)
    return {
        "kind": "forecast",
        "predictionKind": "fifteen_minute_label",
        "instId": prior["instId"],
        "decisionId": prior["decisionId"],
        "horizon_seconds": seconds,
        "targetStart": prior["targetStart"],
        "targetEnd": prior["targetEnd"],
        "availableAt": rows[-1]["ready_ms"],
        "actualBps": change,
        "actualUp": change > 0,
    }


def _missing(prior, reason):
    return {
        "kind": "risk",
        "instId": prior["instId"],
        "decisionId": prior["decisionId"],
        "targetStart": prior["targetStart"],
        "targetEnd": prior["targetEnd"],
        "labelMissing": True,
        "reason": reason,
    }


def finish_labels(session):
    """收尾只收割已完成的公开读取，逐币解释尚未到期和未完成项。绝不等网络。"""
    due = session._state.get("fifteenDue", [])
    if not due:
        return
    run = getattr(session, "_fifteen", None)
    tasks = run.label_tasks if run else {}
    at = session.timeline_ms()
    events = []
    for prior in due:
        task = tasks.get(prior["decisionId"])
        if task and task.done() and not task.cancelled():
            try:
                events.append(task.result())
                continue
            except (*LOCAL, RuntimeError):
                pass
        reason = "收尾时标签尚未到期" if at < prior["targetEnd"] else "收尾时公开标签未核实"
        events.append(_missing(prior, reason))
    session._save(*events, fifteenDue=[])
    session._view["fifteenDueCount"] = 0


def audit(p, generated, reference, receipt):
    return {
        "kind": "forecast",
        "predictionKind": "fifteen_minute",
        "instId": p.symbol,
        "model": MODEL,
        "modelDigest": p.model,
        "modelBuild": p.version,
        "experimentSha256": CONTRACT,
        "decisionId": uuid4().hex,
        "horizon_seconds": p.horizon,
        "targetStart": p.target,
        "targetEnd": p.target + p.horizon * 1000,
        "generatedAt": generated,
        "inputEnd": p.cutoff,
        "issuedAt": p.issued,
        "validUntil": p.expires,
        "observationFreeze": p.target - 10000,
        "availableAt": generated,
        "mode": p.mode,
        "riskStatus": p.quality,
        "catalogDigest": receipt,
        "decisionUp": p.up,
        "decisionScore": float(p.score),
        "probabilityUp": str(p.probability),
        "expectedReturnBps": str(p.mean),
        "referencePx": str(reference),
        "q05Bps": float(p.q05),
        "q50Bps": float(p.q50),
        "q95Bps": float(p.q95),
        "decisionSource": p.direction_source,
        "meanSource": p.mean_source,
        "quantileSources": list(p.quantile_sources),
    }


def _exchange(clock):
    # 匿名观察和会话分别传入 Reader.server_ms 与 DemoAPI.account_clock。
    owner = getattr(clock, "__self__", None)
    source = getattr(owner, "clock", None)
    if not isinstance(source, ExchangeTime):
        features = getattr(owner, "features", None)
        source = getattr(getattr(features, "account_clock", None), "__self__", None)
    return source if isinstance(source, ExchangeTime) else None


def _margin(clock):
    source = _exchange(clock)
    return source.anchor.uncertainty if source and source.anchor else 0


def issued_batch(deployment, items, catalog, clock, target, *, stats=None):
    """本机签发与校准后的交易所时刻可能有毫秒差。不得把实际回读时间写成未来。"""
    from .updates.deployment import Deployment

    if isinstance(deployment, Deployment):
        clock()
        source = _exchange(clock)
        require(source is not None, "无法取得签发校时锚点")
        anchor = source.anchor
        output = deployment.batch(items, catalog, clock=source)
        require(anchor is source.anchor, "签发期间校时基准发生变化")
    else:
        output = deployment.batch(items, catalog)
    if stats is not None:
        stats["inferred"] = sum(isinstance(value, dict) for value in output.values())
    initial = received = clock()
    # 单个异常时戳不能拖过同批其他候选的截止点。仍须经过逐币完整校验。
    stamps = [value.get("issued_at_ms") for value in output.values() if isinstance(value, dict)]
    ahead = [
        s for s in stamps if type(s) is int and received < s <= received + 250 and s < target - 250
    ]
    if ahead:
        time.sleep((max(ahead) - received) / 1000)
        received = clock()
    for item in items:
        symbol = item["request"]["primary"]["symbol"]
        try:
            stamp = output[symbol]["issued_at_ms"]
            if not (
                type(stamp) is int
                and stamp <= initial + 250
                and initial <= received
                and received + _margin(clock) < target
                and stamp <= received
            ):
                continue
            p = forecast(deployment, item, output[symbol], catalog["digest"], received)
        except LOCAL:
            continue
        yield p, received


def issue_groups(model, ready, order, catalog, clock, target, reports):
    """匿名观察和模拟会话只共用签发时钟与隔离计算，不传账户或委托。"""
    from .updates.deployment import Deployment

    # 对真实部署均分到两个有独立资源限额的读取器，避免尾批占用整格。
    width = (
        min(192, (len(order) + 1) // 2)
        if isinstance(model, Deployment) and len(order) >= 24
        else 192
    )
    groups = list(batched(order, width))
    reports.update({group: {} for group in groups})

    def evaluate(group):
        try:
            if clock() + _margin(clock) >= target:
                return [], "本批到达时签发窗口已结束"
            batch = [ready[k] for k in group]
            return list(
                issued_batch(
                    model,
                    batch,
                    catalog,
                    clock,
                    target,
                    stats=reports[group],
                )
            ), "本币输出、时钟或身份核验失败"
        except LOCAL as exc:
            if isinstance(exc, Rejected) and type(model) is Deployment:
                return [], str(exc)
            return [], "本批预测未通过核验"

    # 至多两个隔离进程，各自受同一真实截止约束。始终按原仓在先顺序收集。
    with ThreadPoolExecutor(max_workers=2) as workers:
        for group, (results, reason) in zip(groups, workers.map(evaluate, groups), strict=True):
            yield group, results, reason


class Run:
    def __init__(self, deployment, policy, seats, at, *, mode=None, target_percent=0, home=None):
        self.settings = options(mode, target_percent)
        self.mode = mode
        self.deployment = deployment
        self.snapshot = Snapshot(deployment.capability, policy, seats)
        self.market = Market(home)
        self.next = self.snapshot.capability.grid.next(at)
        self.round = None
        self.registered = {}
        self.display = {}
        self.entered = 0
        self.checked = set()
        self.rejected = set()
        self.attempts = set()
        self.reprice = {}
        self.drift = set()
        self.recent = {}
        self.retry_at = 0
        self.quote_attempts = 0
        self.quote_retry = 0
        self.flat_account = None
        self.previewed = None
        self.label_tasks = {}
        self.labels = None
        self.issue_order = {}

    def record(self, started):
        return {
            "entry": self.rule.entry(),
            "limit": self.seats,
            "model": self.snapshot.capability.digest,
            "startedAt": started,
            **({"options": self.settings} if self.settings else {}),
        }

    @property
    def rule(self):
        return self.snapshot.policy

    @property
    def seats(self):
        return self.snapshot.seats

    def close(self):
        self.market.close()
        if self.labels:
            self.labels.shutdown(wait=False, cancel_futures=True)
        # 非阻塞暂停可与登记并发，执行开关由适配器立即关停。

    def preflight(self, row, at, occupied):
        name = row["instId"]
        require(self.registered.get(name) == row and self.round is not None, INVALID)
        decision = self.round.decisions[name]
        result = self.round.validate(
            name, decision.intent, at, occupied, verified=True, scope="okx-demo"
        )
        require(result.action == "enter" and result.side == row["side"], INVALID)
        return result.side

    def consume(self, row, at, occupied):
        self.preflight(row, at, occupied)
        name = row["instId"]
        result = self.round.consume(
            name, self.round.decisions[name].intent, at, occupied, verified=True, scope="okx-demo"
        )
        del self.registered[name]
        return result.side

    def renew(self, symbol, leg, at, book, current, api):
        held = leg["holding"]
        row = self.registered.pop(symbol, None)
        if not row or row["targetStart"] != held["exitAt"] or not self.round:
            return "input", {}, None
        decision = self.round.decisions[symbol]
        intent = decision.intent
        try:
            decided = self.round.consume(symbol, intent, at, book, verified=True, scope="okx-demo")
        except Rejected:
            return "stale", {}, None
        if self.mode is not None and leg.get("extensions", 0) >= review.MAX_EXTENSIONS:
            return "limit", {}, None
        if decided.action != "hold" or decided.side != current:
            return ("reverse" if intent.reason == "accepted" else "flat"), {}, row
        if self.mode is None:
            return "renew", {}, row
        # 复评只消费本格已封存的同币意图，盘口复核只能否决续持。
        try:
            mark, quote, depth, spread, fee, slip = api.review_market(symbol, leg)
            now = api.account_clock()
        except DemoError as exc:
            if exc.kind not in (
                "protocol",
                "validation",
                "paused",
                "timeout",
                "network",
                "rate_limit",
            ):
                raise
            return "market", {}, None
        except LOCAL:
            return "market", {}, None
        p = decision.prediction
        net = Decimal(held["net"])
        ref = Decimal(row["referencePx"])
        if net * (mark - Decimal(held["normal"])) <= 0:
            return "stop", {}, None
        if signal := exploration.exit_signal(self, net, Decimal(held["average"]), mark):
            return signal, {}, None
        if not (
            p.target <= now < min(p.target + review.GRACE, p.expires, intent.review_at)
            and 0 <= now - quote < QUOTE_MS
        ):
            return "stale", {}, None
        if depth < abs(net):
            return "depth", {}, None
        if fee > 5 or spread > 10 or slip > 10 or abs(mark - ref) > Decimal(".002") * ref:
            return "cost", {}, None
        if self.mode in (DYNAMIC, STRICT):
            direction = "flat" if intent.reason == "direction_or_cost" else current
            code, facts = review.retain(
                current,
                direction,
                p.probability,
                p.mean,
                fee,
                spread,
                slip,
                leg.get("weakWindows", 0),
            )
            return code, facts, row
        return "renew", {}, row

    def _refresh_quotes(self, api, view, t, at):
        # 只更新策略成本。逐币保留本格首个合格样本，不用一次空响应覆盖全池。
        if not (t - 50000 <= at < t - 12000 and at >= self.quote_retry):
            return
        prices = self.market.candidates
        missing = [name for name, (_, _, stamp) in prices.items() if stamp < t - MINUTE]
        if not missing or self.quote_attempts >= 5:
            return
        self.quote_attempts += 1
        self.quote_retry = at + 6000
        try:
            fresh = api.fifteen_quotes()
            received = api.account_clock()
            if received + _margin(api.account_clock) <= t - 10000:
                for name in missing:
                    if name in fresh and t - MINUTE <= fresh[name][2] <= received:
                        prices[name] = fresh[name]
        except LOCAL:
            view["experimentStatus"] = "模拟报价读取失败，缺报价的合约不得登记交易意图。"

    def _outcome(self, target, at):
        market = self.market
        candidates = market.candidates if market.target == target else {}
        names = market.ready.copy().keys() & candidates.keys()
        return {
            "target": target,
            "predicted": 0,
            "entered": 0,
            "signal": 0,
            "tail": 0,
            "unverified": 0,
            "other": 0,
            "checked": 0,
            "price": 0,
            "rejected": 0,
            "batches": 0,
            "issueMs": 0,
            "commitMs": 0,
            "registered": 0,
            "late": False,
            "marketCount": len(candidates),
            "frozenCount": len(names),
            "quotedCount": sum(
                target - MINUTE <= candidates[n][2] <= target - 10000 for n in names
            ),
            "issueLeftMs": max(0, target - at),
            "inferredCount": 0,
            "quoteAttempts": self.quote_attempts if market.target == target else 0,
            "referenceBlocked": len(market.reference_blocked) if market.target == target else 0,
            "referenceFailures": len(market.reference_failures) if market.target == target else 0,
            "pageFailures": len(market.page_failures) if market.target == target else 0,
        }

    @staticmethod
    def _miss(session, outcome, reason):
        outcome.update(missedReason=reason)
        session._view.update(fifteenOutcome=outcome, fifteenQueue=0, experimentStatus=reason)
        session._save(
            {
                "kind": "risk",
                "slotMissed": True,
                "targetStart": outcome["target"],
                "reason": reason,
                **outcome,
            },
            fifteenLast=outcome["target"],
        )

    def _publish(self, session, account, target):
        api = session._binding.api
        market = self.market
        self.round = Round(self.snapshot, target, market.candidates)
        self.registered = {}
        self.display = {}
        self.frozen_specs = market.previous.copy()
        self.checked = set()
        self.rejected = set()
        self.attempts = set()
        self.reprice = {}
        self.drift = set()
        rows = {}
        # 每个候选都参与。先处理原仓，过期不补签。每批受同一模型、时钟、目录约束。
        # 模型只消费冻结行情。没有合格报价的预测可记录，不能登记意图或获执行权。
        ready = {
            n: item
            for n, item in market.ready.copy().items()
            if n in market.candidates and n not in market.failed
        }
        outcome = self._outcome(target, api.account_clock())
        quoted = {n for n in ready if target - MINUTE <= market.candidates[n][2] <= target - 10000}
        outcome["quotedCount"] = len(quoted)
        start = time.monotonic()
        order = sorted(
            ready, key=lambda n: (n not in account.positions, self.issue_order.get(n, 0), n)
        )
        reports = {}
        for group, results, reason in issue_groups(
            self.deployment, ready, order, market.catalog, api.account_clock, target, reports
        ):
            for p, received in results:
                price = ready[p.symbol]["request"]["primary"]["bars"][-1]["close"]
                point = audit(p, received, price, market.catalog["digest"])
                rows[p.symbol] = (point, p)
                self.issue_order[p.symbol] = target
            for name in group:
                if name not in rows:
                    market.failed[name] = reason
        issued = time.monotonic()
        views = session._view
        outcome.update(
            predicted=len(rows),
            batches=len(reports),
            issueMs=int((issued - start) * 1000),
            inferredCount=sum(group.get("inferred", 0) for group in reports.values()),
        )
        views.update(
            fifteenOutcome=outcome,
            fifteenQueue=0,
            fifteenReady=len(ready),
            fifteenPredicted=len(rows),
            fifteenSkipped=market.total - len(rows),
        )
        if not rows:
            if not market.candidates:
                reason = "本格没有符合合约、报价和策略资格的候选。"
            elif not ready:
                if outcome["referenceBlocked"] or outcome["referenceFailures"]:
                    reason = "本格缺少经确认的 BTC 或 ETH 参考行情，未能冻结模型输入。"
                elif views.get("fifteenDeferred"):
                    reason = "本格预热未完成，下轮继续补齐历史。已有保护保持不变。"
                else:
                    reason = "冻结前未能核实目标分钟线、参考行情或输入精度。"
            elif api.account_clock() + _margin(api.account_clock) >= target - 150:
                reason = "签发窗口剩余时间不足，未按时收到可核实的预测。"
            elif not outcome["inferredCount"]:
                reason = "冻结输入已就绪，推理进程未在预算内返回通过核验的输出。"
            else:
                reason = "模型输出的时钟、来源或契约核验失败，没有可用预测。"
            self._miss(session, outcome, reason)
            return
        due = session._state.get("fifteenDue", [])
        labels = [
            {
                k: point[k]
                for k in ("instId", "decisionId", "targetStart", "targetEnd", "horizon_seconds")
            }
            for point, _ in rows.values()
        ]
        session._save(
            *(point for point, _ in rows.values()), fifteenDue=[*due, *labels], fifteenLast=target
        )
        session._view["fifteenDueCount"] = len(due) + len(labels)
        committed = api.account_clock()
        views = session._view
        outcome = views["fifteenOutcome"]
        outcome["commitMs"] = int((time.monotonic() - issued) * 1000)
        if committed + _margin(api.account_clock) >= target:
            outcome.update(late=True, unverified=len(rows))
            views["experimentStatus"] = "预测落账迟到，整格禁止新增。"
            return
        positions = {}
        for name, pos in account.positions.items():
            face = Decimal(session._state["book"][name]["face"])
            size = max(1, int(abs(pos.net) * face * pos.mark * 10000 / account.balance.equity))
            positions[name] = size if pos.net > 0 else -size
        records = []
        staged = {}
        for name, (point, p) in rows.items():
            if name not in quoted:
                continue
            cost = Decimal(self.rule.comparisonBps) + market.candidates[name][1]
            try:
                leg = session._state.get("book", {}).get(name, {})
                weak = (
                    leg.get("weakWindows", 0)
                    if self.mode in (DYNAMIC, STRICT) and self.rule.rebalanceEvery == 1
                    else None
                )
                intent = self.round.register(name, p, committed, positions, cost, weak_windows=weak)
            except Rejected:
                continue
            row = {
                **point,
                "committedAt": committed,
                "forecastKeySha256": sha(f"{p.model}/{p.symbol}/{p.target}/{p.horizon}".encode()),
                "side": intent.side,
                "reviewAt": intent.review_at,
                "signalCheck": self.rule.diagnostics(p, cost),
                "costCovered": abs(p.mean) > cost,
                "estimatedCostBps": str(cost),
                "intent": asdict(intent),
            }
            records.append({**row, "predictionKind": "strategy_intent"})
            staged[name] = row
        outcome = views["fifteenOutcome"]
        outcome["unverified"] = len(rows) - len(records)
        for record in records:
            intent = record["intent"]
            if intent["action"] == "enter":
                key = "entered"
            elif intent["action"] == "skip":
                key = "tail" if intent["reason"] == "tail_risk" else "signal"
            else:
                key = "other"
            outcome[key] += 1
        for direction in ("long", "short"):
            side = [row for row in records if row["side"] == direction]
            outcome[direction + "Count"] = len(side)
            outcome[direction + "Transfer"] = sum(row["mode"] != "native" for row in side)
        outcome["coveredSignals"] = sum(
            Decimal(row["signalCheck"]["meanAfterCostBps"]) > 0 for row in records
        )
        outcome["standby"] = sum(row["intent"]["reason"] == "requires_vacancy" for row in records)
        unavailable = len(rows.keys() - quoted)
        if unavailable:
            reason = f"{unavailable} 个合约已有预测，但冻结前缺少有效模拟报价，未登记交易意图。"
            outcome["registrationIssue"] = reason
            views["experimentStatus"] = reason
            records.append(
                {
                    "kind": "risk",
                    "targetStart": target,
                    "quoteMissing": unavailable,
                    "reason": reason,
                    "quoteAttempts": self.quote_attempts,
                }
            )
        if records:
            session._save(*records)
            views = session._view
            outcome["commitMs"] = int((time.monotonic() - issued) * 1000)
            if api.account_clock() + _margin(api.account_clock) >= target:
                self.round.decisions.clear()
                outcome.update(late=True)
                views["experimentStatus"] = "意图落账迟到，本格仅处理退出。"
                return
            if not staged:
                return
            self.registered = staged
            self.display = staged.copy()
            outcome["registered"] = len(staged)
            names = self.round.ranked() or sorted(self.registered)
            views.update(
                fifteenPoint=self.registered[names[0]], fifteenQueue=len(self.round.ranked())
            )
            views["experimentStatus"] = "已逐币冻结预测与策略意图，等待目标时刻复核。"

    def _entries(self, session, account, now):
        r = self.round
        if not r or not self.registered or not r.target <= now < r.target + MINUTE:
            session._view["fifteenQueue"] = 0
            return
        book = session._state.get("book", {})
        if session._review or len(book) >= self.seats or session._binding.api._unknown:
            if len(book) >= self.seats and not session._state.get("pending"):
                session._view["fifteenQueue"] = 0
            return
        risk_book = portfolio.reserve_view(account, book, session._proofs, now)
        if any(v.get("pending") for v in risk_book.values()):
            return
        waiting = [s for s in r.ranked() if s not in self.attempts and s not in book]
        names = sorted(
            [s for s in waiting if self.reprice.get(s, (0, 0))[0] <= now],
            key=lambda s: self.reprice.get(s, (0, 0))[1],
        )
        if waiting and not names:
            return
        if not names:
            session._view["fifteenQueue"] = 0
            return
        api = session._binding.api
        try:
            _, _, _, prices = api.three_market()
        except LOCAL:
            session._view["experimentStatus"] = "无法复核模拟市场清单，暂停本次新增。"
            return
        # 原账本先核对上一笔在途与保护，再处理下一个候选。
        for name in names:
            self.attempts.add(name)
            if name not in prices or name not in self.registered:
                continue
            row = self.registered[name]
            current = api.features.specs[name]
            pair = self.frozen_specs[name]
            if not all(
                matches_spec(prod, spec)
                for prod, spec in zip(current[0:2], reversed(pair), strict=True)
            ):
                continue
            if not session._active.is_set() or session._closing.is_set():
                return
            entry = dict(row)
            reason = session._three_entry(account, entry, self, risk_book)
            if reason == review.WAIT_GAIN:
                self.recent[name] = entry
            # 只接受委托生成前由报价复核给出的具名错误。任何已消费、在途或未知请求都不再尝试。
            count = self.reprice.get(name, (0, 0))[1]
            if (
                entry.get("priceDrift") is True
                and name in self.registered
                and name not in r.consumed
                and not api._unknown
                and not session._state.get("pending")
                and count < 3
                and session.timeline_ms() + 5000 < r.target + MINUTE
            ):
                self.reprice[name] = (session.timeline_ms() + 5000, count + 1)
                self.attempts.discard(name)
                reason = "标记价格偏离超限，尚未提交，稍后重新核价。"
            if entry.get("priceDrift") is True:
                self.drift.add(name)
            else:
                self.drift.discard(name)
            session._save(
                {
                    "kind": "risk",
                    "instId": name,
                    "decisionId": row["decisionId"],
                    "reason": reason,
                    "costSkipped": reason in review.COST_SKIPS,
                    **{
                        key: value
                        for key, value in api.sizing.items()
                        if key
                        in {
                            "entryVwap",
                            "entryQuoteAt",
                            "entryImpactBps",
                            "entryDriftBps",
                            "entrySlipBps",
                            "entrySpreadBps",
                            "entryFeeBps",
                            "targetQty",
                            "plannedQty",
                            "sizeReason",
                            "sizeCaps",
                        }
                    },
                    **{
                        k: entry[k]
                        for k in ("entryCheck", *review.COST_FIELDS, *review.REENTRY_FIELDS)
                        if k in entry
                    },
                }
            )
            outcome = session._view.get("fifteenOutcome")
            if outcome and outcome["target"] == r.target:
                self.checked.add(row["decisionId"])
                outcome["checked"] = len(self.checked)
                outcome["price"] = len(self.drift)
                outcome["rechecking"] = len(set(self.reprice) - self.attempts)
                if not entry.get("priority") and name in self.attempts:
                    self.rejected.add(row["decisionId"])
                outcome["rejected"] = len(self.rejected)
                outcome["lastSymbol"] = name
            session._view["experimentStatus"] = reason
            session._view["fifteenQueue"] = len([s for s in waiting if s not in self.attempts])
            return

    def _prefetch_labels(self, session, due, at):
        # 仅有一个匿名读取线程，最多排八条。登记或账户读取也可能跨入末分钟。
        if not due or at >= self.next - MINUTE:
            return
        tasks = self.label_tasks
        for prior in due:
            if len(tasks) >= 8 or self.market.stop.is_set():
                break
            key = prior["decisionId"]
            if key in tasks or at < max(prior["targetEnd"], prior.get("retryAt", 0)):
                continue
            if session.timeline_ms() >= self.next - MINUTE:
                break
            if self.labels is None:
                self.labels = ThreadPoolExecutor(max_workers=1, thread_name_prefix="public-label")
            try:
                tasks[key] = self.labels.submit(label, session._binding.api.features, prior)
            except RuntimeError:
                break  # 暂停与本轮调度相交，未完任务保留在原检查点

    def _label(self, session, at):
        # 任务只接触匿名行情。队列与结果由会话线程同事务写入，不把账本交给线程。
        due = session._state.get("fifteenDue", [])
        session._view["fifteenDueCount"] = len(due)
        if not due or self.market.stop.is_set():
            return
        tasks = self.label_tasks
        # 空队列先启动，已有任务先收割。每拍只预取一次，不让满队列空过一拍。
        refill = bool(tasks)
        if not refill:
            self._prefetch_labels(session, due, at)
        if not tasks:
            return
        # 只在无未决委托且空闲时让出一次调度片，永不等待网络或收尾。
        if not session._state.get("pending") and at < self.next - MINUTE:
            wait(tuple(tasks.values()), timeout=0.01, return_when=FIRST_COMPLETED)
        events, keep, retried = [], [], []
        for prior in due:
            key = prior["decisionId"]
            task = tasks.get(key)
            if task is None or not task.done():
                keep.append(prior)
                continue
            tasks.pop(key)
            if task.cancelled():
                keep.append(prior)
                continue
            try:
                event = task.result()
            except (*LOCAL, RuntimeError) as exc:
                attempts = prior.get("attempts", 0) + 1
                if attempts >= 4 and at >= prior["targetEnd"] + 120000:
                    events.append(_missing(prior, "公开标签多次缺失或未确认"))
                    continue
                delay = (
                    30000
                    if getattr(exc, "kind", "") == "rate_limit"
                    else min(60000, 5000 * 2 ** min(attempts, 4))
                )
                retried.append(dict(prior, attempts=attempts, retryAt=at + delay))
            else:
                events.append(event)
                session._view["fifteenLabel"] = event
        remaining = keep + retried
        if events or retried:
            session._save(*events, fifteenDue=remaining)
            session._view["fifteenDueCount"] = len(remaining)
        if refill:
            self._prefetch_labels(session, remaining, at)

    def _scan(self, session, t, at):
        """首轮立即查清单。冻结后和跨日空档只预览，新目标必须重新取得有效清单。"""
        if self.market.target == t or at < self.retry_at:
            return
        if not t - STEP <= at < t - 10000 and self.previewed == t:
            return
        api = session._binding.api
        view = session._view
        if view.get("fifteenTarget") != t:
            view.pop("fifteenPoint", None)
            view.pop("fifteenScannedAt", None)
            view.update(
                fifteenTarget=t,
                fifteenScanned=0,
                fifteenPagesRemaining=0,
                fifteenBudgetMs=max(0, t - at - 10000),
                fifteenCacheHits=0,
                fifteenRefetched=0,
                fifteenCacheInvalid=0,
                fifteenFetched=0,
                fifteenEligible=0,
                fifteenReady=0,
                fifteenLoaded=0,
                fifteenWarm=0,
                fifteenReused=0,
                fifteenDeferred=0,
                fifteenFailed=0,
                fifteenPredicted=0,
                fifteenSkipped=0,
                fifteenQueue=0,
                fifteenRows=[],
                fifteenPreview=True,
                warmingFifteen=False,
            )
        try:
            _, universe, excluded, prices = api.three_market()
            if not session._active.is_set() or session._closing.is_set():
                return
            received = api.account_clock()
            view.update(fifteenScanned=len(universe) + excluded, fifteenScannedAt=received)
            if not t - STEP <= at < t - 10000 or received >= t - 10000:
                self.previewed = t
                view["experimentStatus"] = (
                    "已扫描市场，当前不在有效采集期。下一可用窗口将重新核对清单。"
                )
                return
            self.market.begin(
                api.features,
                prices,
                view["fifteenScanned"],
                t,
                session._state.get("book", {}),
                self.snapshot,
            )
            if self.market.target != t:
                return
            self.quote_attempts = self.quote_retry = 0
            view.update(fifteenPreview=False, fifteenEligible=len(self.market.candidates))
            view["experimentStatus"] = (
                "已扫描市场，正在分批回读各币本月已确认分钟线。"
                if self.market.candidates
                else "本轮没有符合合约、报价和策略要求的候选。"
            )
        except LOCAL:
            self.retry_at = min(at + 15000, t)
            view["experimentStatus"] = "公开、模拟专户或参考合约清单不完整，稍后重试。"

    def _progress(self, view, t, at):
        market = self.market
        if market.target != t:
            return
        names = set(market.candidates)
        failed = market.failed.copy().keys() & names
        ready = (market.ready.copy().keys() & names) - failed
        warm = (market.warm.copy() & names) | ready
        loaded = (market.loaded.copy() & names) | warm
        deferred = set()
        if at >= t - 10000:
            # 预热未轮到或尚未补满，区别于已确认的缺数。迟到仍不参与本格。
            deferred = names - warm - failed
            failed |= names - ready - deferred
        pages = market.pages.copy()
        view.update(
            fifteenTarget=t,
            fifteenBudgetMs=max(0, t - 10000 - at),
            fifteenPagesRemaining=sum(market.missing_pages(name) for name in names - failed - ready)
            + (market.references_left if names - failed - ready else 0),
            fifteenCacheHits=sum(p.hits for p in pages.values()),
            fifteenRefetched=sum(p.refetched for p in pages.values()),
            fifteenCacheInvalid=sum(p.invalid for p in pages.values()),
            fifteenFetched=sum(p.downloaded for p in pages.values()),
            fifteenLoaded=len(loaded),
            fifteenWarm=len(warm),
            fifteenReused=len(market.reused.copy() & loaded),
            fifteenDeferred=len(deferred),
            fifteenReady=len(ready),
            fifteenFailed=len(failed),
            warmingFifteen=bool(names - ready - failed) and at < t - 10000,
        )
        decisions = self.display if self.round and self.round.target == t else {}
        results = []
        for name in sorted(
            names, key=lambda s: (s not in market.held, s not in decisions, s not in ready, s)
        ):
            phase = (
                "ready"
                if name in ready
                else "gap"
                if name in failed
                else "loading"
                if name in loaded
                else "queued"
            )
            item = {"instId": name, "phase": phase}
            if name in market.first_ready:
                item["firstReadyAt"] = market.first_ready[name]
            if name in failed:
                item["reason"] = market.failed.get(name, "参考行情或本格末段尚未核实")
            if name in deferred:
                item["deferred"] = True
                item["reason"] = "截至冻结点仍未补齐当月历史"
            elif name in warm and phase == "loading":
                item["warm"] = True
            if name in ready and not t - MINUTE <= market.candidates[name][2] <= t - 10000:
                item["reason"] = "冻结前缺有效模拟报价，仅核验预测，不登记意图"
            if name in decisions:
                row = decisions[name]
                item.update(
                    side=row["side"],
                    action=row["intent"]["action"],
                    intentReason=row["intent"]["reason"],
                    reason={
                        "accepted": "策略条件通过，仍须核实执行条件",
                        "requires_vacancy": "候补待空席",
                        "direction_or_cost": "方向或比较收益未达标",
                        "tail_risk": "不利尾部超过限制",
                    }.get(row["intent"]["reason"], "按原策略复评"),
                    **{
                        k: row[k]
                        for k in (
                            "probabilityUp",
                            "expectedReturnBps",
                            "mode",
                            "decisionUp",
                            "decisionScore",
                            "q05Bps",
                            "q50Bps",
                            "q95Bps",
                            "estimatedCostBps",
                            "decisionId",
                        )
                        if k in row
                    },
                )
            results.append(item)
        view["fifteenRows"] = results

    def before_account(self, session):
        # 只有上轮核清空仓且采集已冻结，才可在账户读取前签发。
        # 不进入 _entries。目标时刻仍须经本轮专户对账和写入前复核。
        at = session.timeline_ms()
        sampled = session._view.get("lastAccountAt")
        t = self.next
        if (
            self.flat_account is None
            or self.market.target != t
            or not t - 5000 <= at < t
            or not isinstance(sampled, int)
            or not 0 <= at - sampled < 12000
            or session._binding.api._unknown
            or session._state.get("fifteenLast", 0) >= t
            or (self.round and self.round.target == t)
            or not self.snapshot.valid(t)
        ):
            return
        self._issue(session, self.flat_account, t, at)

    def step(self, session, account):
        at = session.timeline_ms()
        if at >= self.next:
            prior = self.next
            if (
                self.snapshot.valid(prior)
                and session._state.get("fifteenLast", 0) < prior
                and not (self.round and self.round.target == prior)
            ):
                reason = (
                    "本格未能在冻结前取得有效候选清单。"
                    if self.market.target != prior
                    else "账户轮询或调度跨过签发窗口，未补发过期预测。"
                )
                self._miss(session, self._outcome(prior, at), reason)
            self.next = self.snapshot.capability.grid.next(at)
        t = self.next
        view = session._view
        view["nextFifteenAt"] = t
        if self.round and at >= self.round.target:
            self._entries(session, account, at)
            if at < self.round.target + MINUTE and (self.display or session._state.get("pending")):
                self._label(session, at)
                return
        if at < t - 15000:
            self._label(session, at)
        view = session._view
        if not self.snapshot.valid(t):
            view["warmingFifteen"] = False
            view["experimentStatus"] = "模型或策略已到期，仅保护和收尾。"
            return
        api = session._binding.api
        self._scan(session, t, at)
        if self.market.target != t:
            return
        self._refresh_quotes(api, view, t, at)
        at = session.timeline_ms()
        self._progress(view, t, at)
        if (
            not t - 5000 <= at < t
            or session._state.get("fifteenLast", 0) >= t
            or (self.round and self.round.target == t)
        ):
            return
        self._issue(session, account, t, at)

    def _issue(self, session, account, t, at):
        try:
            self._publish(session, account, t)
            self._progress(session._view, t, at)
        except LOCAL:
            self.registered = {}
            if self.round and self.round.target == t:
                self.round.decisions.clear()
            reason = "本格推理、市场时钟或账户快照核验失败，保留退出。"
            if session._state.get("fifteenLast", 0) < t:
                self._miss(session, self._outcome(t, at), reason)
            else:
                session._view["experimentStatus"] = reason
                session._view["fifteenOutcome"]["registrationIssue"] = reason


def matches_spec(product, spec):
    return product.symbol == spec["instId"] and (
        product.contract_value,
        product.lot,
        product.minimum,
        product.tick,
    ) == tuple(Decimal(spec[k]) for k in ("ctVal", "lotSz", "minSz", "tickSz"))
