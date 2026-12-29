"""部署通道适配器。模型只读行情，策略只读预测与组合，宿主独占登记、核对和授权。"""

from dataclasses import asdict
from decimal import Decimal
from itertools import batched
from uuid import uuid4

from . import demo_portfolio as portfolio
from .abi.bcd import forecast
from .abi.runtime import Round, Snapshot
from .demo_target_market import Market, market_rows
from .settings import Rejected
from .strategies.intent import Policy
from .updates.payload import require, sha
from .updates.research_replay import MINUTE

MODEL = "ProvMO-15M"
STEP = 900_000
LEGACY = "d4750a9fe151a0496f0b2996e69e67d6d3f24b9b45f5cd46f2edc23f3bd452b3"
CONTRACT = sha(b"autosali.intent.v1/provmo.forecast.v1/okx-demo/isolated-net-no-add-reduce-only.v1")
INVALID = "官方模拟部署、意图策略或本场授权未核实"
WAIT = "等待下一次预测，行情缺失或迟到不补单。"
LOCAL = (ValueError, ArithmeticError, OSError, TypeError, KeyError)


def restore_policy(record, digest):
    entry = record["entry"]
    rule = Policy.parse(entry["rule"])
    require(
        rule.entry() == entry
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


class Run:
    def __init__(self, deployment, policy, seats, at):
        self.deployment = deployment
        self.snapshot = Snapshot(deployment.capability, policy, seats)
        self.market = Market()
        self.next = self.snapshot.capability.grid.next(at)
        self.round = None
        self.registered = {}
        self.entered = 0
        self.attempts = set()
        self.retry_at = 0
        self.quoted = 0

    @property
    def rule(self):
        return self.snapshot.policy

    @property
    def seats(self):
        return self.snapshot.seats

    def close(self):
        self.market.close()
        # 非阻塞暂停可与登记并发，执行开关由适配器立即关停。

    def consume(self, row, at, occupied):
        name = row["instId"]
        require(self.registered.get(name) == row and self.round is not None, INVALID)
        decision = self.round.decisions[name]
        result = self.round.consume(
            name, decision.intent, at, occupied, verified=True, scope="okx-demo"
        )
        require(result.action == "enter" and result.side == row["side"], INVALID)
        del self.registered[name]
        return result.side

    def renew(self, symbol, held, at, book, current):
        row = self.registered.pop(symbol, None)
        if not row or row["targetStart"] != held["exitAt"] or not self.round:
            return None
        intent = self.round.decisions[symbol].intent
        try:
            decided = self.round.consume(symbol, intent, at, book, verified=True, scope="okx-demo")
        except Rejected:
            return None
        return row if decided.action == "hold" and decided.side == current else None

    def _publish(self, session, account, target):
        api = session._binding.api
        market = self.market
        self.round = Round(self.snapshot, target, market.candidates)
        self.registered = {}
        self.frozen_specs = market.previous.copy()
        self.attempts = set()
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
            batch = self.deployment.batch([ready[k] for k in group], market.catalog)
            received = api.account_clock()
            for name in group:
                item = ready[name]
                try:
                    p = forecast(
                        self.deployment, item, batch[name], market.catalog["digest"], received
                    )
                    point = audit(
                        p,
                        max(received, p.issued),
                        item["request"]["primary"]["bars"][-1]["close"],
                        market.catalog["digest"],
                    )
                    rows[name] = (point, p)
                except LOCAL:
                    market.failed[name] = "本币输出、时钟或身份核验失败"
        views = session._view
        views.update(
            fifteenReady=len(ready),
            fifteenPredicted=len(rows),
            fifteenSkipped=market.total - len(rows),
        )
        if not rows:
            views["experimentStatus"] = "本格无按时完整的目标输入或预测，保留已有保护。"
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
                intent = self.round.register(name, p, committed, positions, cost)
            except Rejected:
                continue
            row = {
                **point,
                "committedAt": committed,
                "side": intent.side,
                "reviewAt": intent.review_at,
                "costCovered": abs(p.mean) > cost,
                "estimatedCostBps": str(cost),
                "intent": asdict(intent),
            }
            records.append({**row, "predictionKind": "strategy_intent"})
            self.registered[name] = row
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
        names = [s for s in r.ranked() if s not in self.attempts and s not in book]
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
            session._view["experimentStatus"] = session._three_entry(
                account, dict(row), self, risk_book
            )
            session._view["fifteenQueue"] = len(names) - 1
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

    def step(self, session, account):
        at = session.timeline_ms()
        if at >= self.next:
            self.next = self.snapshot.capability.grid.next(at)
        t = self.next
        view = session._view
        view["nextFifteenAt"] = t
        if self.round and at >= self.round.target:
            self._entries(session, account, at)
            if at < self.round.target + MINUTE:
                self._label(session, at)
                return
        if at < t - 15000:
            self._label(session, at)
        view = session._view
        if not self.snapshot.valid(t):
            view["experimentStatus"] = "模型或策略已到期，仅保护和收尾。"
            return
        api = session._binding.api
        if self.market.target != t and self.retry_at <= at < t - 10000 and at >= t - 899000:
            try:
                _, universe, excluded, prices = api.three_market()
                self.market.begin(
                    api.features,
                    prices,
                    len(universe) + excluded,
                    t,
                    session._state.get("book", {}),
                    self.snapshot,
                )
                view.update(
                    fifteenScanned=self.market.total, fifteenEligible=len(self.market.candidates)
                )
            except LOCAL:
                self.retry_at = at + 15000
                view["experimentStatus"] = "公开、模拟专户或参考合约清单不完整，稍后重试。"
                return
        if self.market.target == t and t - 40000 <= at < t - 12000 and self.quoted != t:
            # 长时间预热后，在冻结前用本轮模拟公开报价更新策略成本。执行前另核盘口。
            try:
                fresh = api.fifteen_quotes()
            except LOCAL:
                view["experimentStatus"] = "行情成本更新失败，过期报价不得入选。"
            else:
                self.quoted = t
                self.market.candidates = {s: fresh[s] for s in self.market.candidates if s in fresh}
                view["fifteenEligible"] = len(self.market.candidates)
        view["warmingFifteen"] = self.market.target == t and at < t - 10000
        if (
            self.market.target != t
            or at < t - 5000
            or session._state.get("fifteenLast", 0) >= t
            or (self.round and self.round.target == t)
        ):
            return
        try:
            self._publish(session, account, t)
        except LOCAL:
            view["experimentStatus"] = "本格推理、市场时钟或账户快照核验失败，保留退出。"


def matches_spec(product, spec):
    return product.symbol == spec["instId"] and (
        product.contract_value,
        product.lot,
        product.minimum,
        product.tick,
    ) == tuple(Decimal(spec[k]) for k in ("ctVal", "lotSz", "minSz", "tickSz"))
