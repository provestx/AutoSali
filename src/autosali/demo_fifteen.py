"""部署通道适配器。模型只读行情，策略只读预测与组合，宿主独占登记、核对和授权。"""

import time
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


def issued_batch(deployment, items, catalog, clock, target):
    """本机签发与校准后的交易所时刻可能有毫秒差。不得把实际回读时间写成未来。"""
    output = deployment.batch(items, catalog)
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
                and initial <= received < target
                and stamp <= received
            ):
                continue
            p = forecast(deployment, item, output[symbol], catalog["digest"], received)
        except LOCAL:
            continue
        yield p, received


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
        self.attempts = set()
        self.reprice = {}
        self.drift = set()
        self.recent = {}
        self.retry_at = 0
        self.quoted = 0
        self.previewed = None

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

    def _publish(self, session, account, target):
        api = session._binding.api
        market = self.market
        self.round = Round(self.snapshot, target, market.candidates)
        self.registered = {}
        self.display = {}
        self.frozen_specs = market.previous.copy()
        self.attempts = set()
        self.reprice = {}
        self.drift = set()
        rows = {}
        # 每个候选都参与。先处理原仓，过期不补签。每批受同一模型、时钟、目录约束。
        ready = {
            name: item
            for name, item in market.ready.copy().items()
            if name in market.candidates and target - MINUTE <= market.candidates[name][2] < target
        }
        order = sorted(ready, key=lambda name: (name not in account.positions, name))
        for group in batched(order, 192):
            if api.account_clock() >= target:
                break
            batch = [ready[k] for k in group]
            for p, received in issued_batch(
                self.deployment, batch, market.catalog, api.account_clock, target
            ):
                price = ready[p.symbol]["request"]["primary"]["bars"][-1]["close"]
                point = audit(p, received, price, market.catalog["digest"])
                rows[p.symbol] = (point, p)
            for name in group:
                if name not in rows:
                    market.failed[name] = "本币输出、时钟或身份核验失败"
        views = session._view
        views.update(
            fifteenOutcome={
                "target": target,
                "predicted": len(rows),
                "entered": 0,
                "signal": 0,
                "tail": 0,
                "unverified": 0,
                "other": 0,
                "checked": 0,
                "price": 0,
                "rejected": 0,
            },
            fifteenReady=len(ready),
            fifteenPredicted=len(rows),
            fifteenSkipped=market.total - len(rows),
        )
        if not rows:
            views["experimentStatus"] = (
                "本格预热未完成，下轮继续补齐历史。已有保护保持不变。"
                if views.get("fifteenDeferred")
                else "本格无按时完整的目标输入或预测，保留已有保护。"
            )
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
        committed = api.account_clock()
        views = session._view
        if committed >= target:
            views["experimentStatus"] = "预测落账迟到，整格禁止新增。"
            return
        positions = {}
        for name, pos in account.positions.items():
            face = Decimal(session._state["book"][name]["face"])
            size = max(1, int(abs(pos.net) * face * pos.mark * 10000 / account.balance.equity))
            positions[name] = size if pos.net > 0 else -size
        records = []
        for name, (point, p) in rows.items():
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
                "costCovered": abs(p.mean) > cost,
                "estimatedCostBps": str(cost),
                "intent": asdict(intent),
            }
            records.append({**row, "predictionKind": "strategy_intent"})
            self.registered[name] = row
        self.display = self.registered.copy()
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
        if records:
            session._save(*records)
            views = session._view
            if api.account_clock() >= target:
                self.registered = {}
                views["experimentStatus"] = "意图落账迟到，本格仅处理退出。"
                return
            names = self.round.ranked() or sorted(self.registered)
            views.update(
                fifteenPoint=self.registered[names[0]], fifteenQueue=len(self.round.ranked())
            )
            views["experimentStatus"] = "已逐币冻结预测与策略意图，等待目标时刻复核。"

    def _entries(self, session, account, now):
        r = self.round
        if not r or not r.target <= now < r.target + MINUTE:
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
                        k: entry[k]
                        for k in ("entryCheck", *review.COST_FIELDS, *review.REENTRY_FIELDS)
                        if k in entry
                    },
                }
            )
            outcome = session._view.get("fifteenOutcome")
            if outcome and outcome["target"] == r.target:
                outcome["checked"] += 1
                outcome["price"] = len(self.drift)
                outcome["rechecking"] = len(set(self.reprice) - self.attempts)
                if not entry.get("priority"):
                    outcome["rejected"] += 1
                outcome["lastSymbol"] = name
            session._view["experimentStatus"] = reason
            session._view["fifteenQueue"] = len([s for s in waiting if s not in self.attempts])
            return

    def _label(self, session, at):
        due = session._state.get("fifteenDue", [])
        if not due or at < due[0]["targetEnd"] or session._state.get("pending"):
            return
        try:
            event = label(session._binding.api.features, due[0])
        except LOCAL:
            if at >= due[0]["targetEnd"] + 120000:
                session._save(
                    {
                        "kind": "risk",
                        "instId": due[0]["instId"],
                        "reason": "标签缺失",
                        "decisionId": due[0]["decisionId"],
                    },
                    fifteenDue=due[1:],
                )
        else:
            session._save(event, fifteenDue=due[1:])
            session._view["fifteenLabel"] = event

    def _scan(self, session, t, at):
        """首轮立即查清单。冻结后和跨日空档只预览，新目标必须重新取得有效清单。"""
        if self.market.target == t or at < self.retry_at:
            return
        if not t - STEP <= at < t - 10000 and self.previewed == t:
            return
        api = session._binding.api
        view = session._view
        try:
            _, universe, excluded, prices = api.three_market()
            if not session._active.is_set() or session._closing.is_set():
                return
            view.update(
                fifteenScanned=len(universe) + excluded,
                fifteenScannedAt=at,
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
            if not t - STEP <= at < t - 10000 or api.account_clock() >= t - 10000:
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
        view.update(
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
        for name in sorted(names, key=lambda s: (s not in decisions, s not in ready, s))[:256]:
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
            if name in deferred:
                item["deferred"] = True
            elif name in warm and phase == "loading":
                item["warm"] = True
            if name in decisions:
                row = decisions[name]
                item.update(
                    side=row["side"],
                    action=row["intent"]["action"],
                    probabilityUp=row["probabilityUp"],
                    expectedReturnBps=row["expectedReturnBps"],
                )
            results.append(item)
        view["fifteenRows"] = results

    def step(self, session, account):
        at = session.timeline_ms()
        if at >= self.next:
            self.next = self.snapshot.capability.grid.next(at)
        t = self.next
        view = session._view
        view["nextFifteenAt"] = t
        if self.round and at >= self.round.target:
            self._entries(session, account, at)
            if at < self.round.target + MINUTE and (
                self.round.decisions or session._state.get("pending")
            ):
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
        if t - 40000 <= at < t - 12000 and self.quoted != t:
            # 长时间预热后，在冻结前用本轮模拟公开报价更新策略成本。执行前另核盘口。
            try:
                fresh = api.fifteen_quotes()
            except LOCAL:
                view["experimentStatus"] = "行情成本更新失败，过期报价不得入选。"
            else:
                self.quoted = t
                self.market.candidates = {s: fresh[s] for s in self.market.candidates if s in fresh}
                view["fifteenEligible"] = len(self.market.candidates)
        self._progress(view, t, at)
        if (
            at < t - 5000
            or session._state.get("fifteenLast", 0) >= t
            or (self.round and self.round.target == t)
        ):
            return
        try:
            self._publish(session, account, t)
            self._progress(session._view, t, at)
        except LOCAL:
            self.registered = {}
            session._view["experimentStatus"] = "本格推理、市场时钟或账户快照核验失败，保留退出。"


def matches_spec(product, spec):
    return product.symbol == spec["instId"] and (
        product.contract_value,
        product.lot,
        product.minimum,
        product.tick,
    ) == tuple(Decimal(spec[k]) for k in ("ctVal", "lotSz", "minSz", "tickSz"))
