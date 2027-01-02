"""官方模拟配对运行器。后台持有行情线程，账户、授权和写操作始终在原会话串行路径。"""

from copy import deepcopy
from threading import Event

from . import demo_fifteen as fifteen
from . import demo_portfolio as portfolio
from . import flow_orders
from .abi.compatibility import DEMO, group_policy
from .abi.flow_source import SCHEMA
from .abi.forecast_group import REVIEW
from .demo_review import GRACE, MAX_EXTENSIONS
from .demo_three_strategy import CASH, FULL, exit_signal
from .flow_market import FlowMarket
from .settings import Rejected
from .strategies import modules
from .updates.payload import require

INVALID = "配对操作与本场确认的模型、策略、席位或模拟专户不符"


def identity(record):
    pair = record.get("pair")
    if pair is None:
        return {}
    require(
        type(pair) is dict
        and set(pair) - {"historical", "moduleChoice"}
        == {"schema", "version", "manifest", "selection"}
        and ("historical" not in pair or pair["historical"] is True)
        and pair["schema"] == SCHEMA
        and pair["manifest"] == record["model"]
        and type(pair["version"]) is str
        and type(pair["selection"]) is list
        and len(pair["selection"]) == 4
        and (
            "moduleChoice" not in pair
            or modules.valid_choice(pair["moduleChoice"])
            and pair["moduleChoice"]["policy"] == record["entry"]["digest"]
        )
        and record["options"]
        == fifteen.options(
            fifteen.STRICT,
            FULL if pair.get("moduleChoice", {}).get("budget") == CASH else record["limit"] * 5,
        ),
        INVALID,
    )
    return {
        "pairVersion": pair["version"],
        **({"moduleChoice": pair["moduleChoice"]} if "moduleChoice" in pair else {}),
        "pairManifest": pair["manifest"],
        "pairHistorical": pair.get("historical", False),
    }


class PairRun:
    mode = fifteen.STRICT
    flat_account = None
    entered = 0

    def __init__(self, *, api, version, manifest, seats, root, historical=False, choice=None):
        require(type(seats) is int and (1 if choice else 2) <= seats <= 5, INVALID)
        self.api = api
        self.seats = seats
        self.target = 5 * seats
        self.settings = fifteen.options(self.mode, self.target)
        self.closed = Event()
        self.market = FlowMarket(
            version=version, manifest=manifest, root=root, historical=historical
        )
        try:
            m = self.market.materials
            self.binding = m.binding
            self.rule = group_policy(m.entries[3]["spec"])
            require(
                m.digest == manifest
                and m.entries[1]["version"] == version
                and self.binding.scope == DEMO
                and self.binding.grid == REVIEW
                and seats <= self.binding.seats
                and self.rule.targetBps <= 400
                and self.rule.coverCosts,
                INVALID,
            )
            self.pair = {
                "schema": SCHEMA,
                "version": version,
                "manifest": manifest,
                "selection": list(self.binding.digests),
            }
            if historical is True:
                self.pair["historical"] = True
            self.module = None
            self.exploration = None
            self.bounded = None
            if choice is not None:
                from .flow_directional import Directional

                target = REVIEW.next(api.timeline_ms())
                self.module = modules.Library().load(m, target, choice)
                self.rule = self.module.rule
                require(
                    seats <= self.rule.maxPositions
                    and (self.module.engine == "directional.v1" or seats >= 2),
                    INVALID,
                )
                self.pair["moduleChoice"] = self.module.confirmed(choice)
                self.bounded = self.module.bounded
                if self.bounded:
                    require(self.bounded.target == target and seats <= self.bounded.seats, INVALID)
                if "explore" in choice:
                    from dataclasses import replace

                    self.exploration = replace(self.module.exploration, seats=seats)
                    require(self.exploration.target == target, INVALID)
                self.target = FULL if choice["budget"] == CASH else self.target
                self.settings = fifteen.options(self.mode, self.target)
                self.orders = {"directional.v1": Directional, "relative.v1": flow_orders.Orders}[
                    self.module.engine
                ](self)
            else:
                self.orders = flow_orders.Orders(self)
            self._handled = None
            self._progress = None
        except BaseException:
            self.close()
            raise

    def valid(self, t):
        return (
            self.binding.valid(t)
            and (
                not getattr(self, "exploration", None)
                or self.exploration.target <= t < self.exploration.until
            )
            and (
                not getattr(self, "bounded", None) or self.bounded.target <= t < self.bounded.until
            )
            and (self.module is None or self.module.first <= t < self.module.until)
        )

    def authorized(self, api, target_percent):
        return (
            api is self.api
            and not self.closed.is_set()
            and target_percent == self.target
            and self.binding == self.market.materials.binding
            and self.pair["selection"] == list(self.binding.digests)
            and (
                self.module is None
                or self.module.confirmed(self.pair["moduleChoice"]) == self.pair["moduleChoice"]
                and self.rule == self.module.rule
            )
            and self.valid(REVIEW.next(api.timeline_ms()))
        )

    def record(self, started):
        return {
            "entry": self.rule.entry(),
            "limit": self.seats,
            "model": self.pair["manifest"],
            "startedAt": started,
            "options": self.settings.copy(),
            "pair": deepcopy(self.pair),
        }

    def close(self):
        if not self.closed.is_set():
            self.closed.set()
            self.market.close()

    def preflight(self, row, at, occupied):
        require(not self.closed.is_set() and self.valid(row["targetStart"]), INVALID)
        return self.orders.preflight(row, at, occupied)

    def consume(self, row, at, occupied):
        require(not self.closed.is_set() and self.valid(row["targetStart"]), INVALID)
        return self.orders.consume(row, at, occupied)

    def before_account(self, session):
        # 此处还没取得本轮账户，不能在此消费意图。
        return None

    def _ready(self, session):
        return not session._state.get("pending") and self._review_ready(session)

    def _review_ready(self, session):
        return (
            not self.closed.is_set()
            and session._active.is_set()
            and not session._closing.is_set()
            and not session._review
            and not session._recovery
            and not session._state.get("finishing")
            and not self.api._unknown
            and session._binding.executor is self.api
            and self.api._fifteen is self
            and session._view["verified"]
            and session._state.get("intentRecord") == self.record(session._view["startedAt"])
        )

    def poll(self, session):
        if self.closed.is_set():
            return
        book = session._state.get("book", {})
        if self.bounded and (self.api._unknown or session._review or session._recovery):
            self.market.suspend_journal()
            return
        if self.orders.plan or any(l.get("pending") for l in book.values()):
            return
        try:
            progress = self.market.step(getattr(self.orders, "journal", flow_orders.journal)(book))
        except (KeyError, ValueError, TypeError, ArithmeticError, Rejected, OSError):
            session._view["experimentStatus"] = "无法确认行情或持仓，本轮只检查保护和退出。"
            self._progress = None
            return
        self._progress = progress
        n = min(96, max(0, progress["mature"]))
        hist = progress.get("history", 0)
        message = progress["reason"]
        if progress.get("decisionTarget") and progress["decisionTarget"] == progress.get(
            "issuedMs"
        ):
            message += " · " + progress["decisionReason"]
        session._view.update(
            pairMature=n,
            pairHistory=hist,
            pairRequired=96,
            pairPool=progress["pool"],
            pairReady=progress["ready"],
            pairHistoryPool=progress.get("historyPool"),
            pairHistoryReady=progress.get("historyReady"),
            pairFeesReady=progress.get("feeReady"),
            pairCachedMinutes=progress.get("cachedMinutes"),
            pairValuation=(
                None
                if progress.get("valuationChecked") is False and not progress.get("valuation")
                else progress.get("valuation")
            ),
            pairTailReady=progress.get("tailReady"),
            experimentStatus=message,
        )
        if progress.get("targetMs"):
            session._view.update(
                nextTargetAt=progress["targetMs"],
                pairCurrentFeesReady=progress.get("currentFeesReady"),
                pairStage=progress.get("status"),
                pairRecordedAt=progress.get("recorded") or None,
                pairIssuedAt=progress.get("issueTarget") or None,
                pairHistoryTarget=progress.get("historyTarget"),
                pairWarmKnown=progress.get("warmKnown"),
                pairSkippedTarget=progress.get("skippedTarget"),
                pairSkippedReason=progress.get("skippedReason"),
                pairLastRound=progress.get("lastRound"),
                pairScreenTarget=progress.get("screenTarget"),
                pairScreenCounts=progress.get("screenCounts"),
                pairDecisionTarget=progress.get("decisionTarget"),
                pairDecisionReason=progress.get("decisionReason"),
            )

    @staticmethod
    def _exit(session, account, symbols, reason):
        for name in sorted(set(symbols)):
            if not session._active.is_set() or session._closing.is_set():
                return
            leg = session._state.get("book", {}).get(name)
            if not leg or leg.get("pending") or not leg.get("holding"):
                continue
            holding = leg["holding"]
            scope = portfolio.scoped(account, name)
            if holding["clOrdId"] in session._original_legs or scope.orders:
                continue
            session._close_leg(name, scope, holding, reason)

    def review_due(self, session, account, due, *, blocked, initial_book=None):
        # 先处理全部到期组。缺预测、时钟或对账时不续期。独立仓的保护逐币核实。
        self._handled = account
        book = session._state["book"]
        target = min(book[s]["holding"]["exitAt"] for s in due)
        exits = None

        def group_of(s):
            return s if self.orders.group_size == 1 else book[s].get("pairGroup")

        def may_renew(name):
            leg = book[name]
            window = self.exploration or self.bounded
            if window is None:
                return leg.get("extensions", 0) < MAX_EXTENSIONS
            # 每格只接受本次已经消费的续持决定，不按累计持仓时间自动续期或平仓。
            current = getattr(self.orders, "round", None)
            position = account.positions.get(name)
            return (
                (
                    window is self.bounded
                    or (window.inventory is not None and leg.get("inventoryPin") == window.pin)
                )
                and self.orders.group_size == 1
                and current is not None
                and current.target == target
                and name in current.consumed
                and current.decisions[name].intent.action == "hold"
                and current.decisions[name].intent.strategy == window.pin
                and self.orders.reviews.get(name, {}).get("lastTarget") == target
                and position is not None
                and not exit_signal(self, position.net, position.average, position.mark)
            )

        isolated = initial_book is not None and bool(self.bounded)
        ready = self._review_ready if isolated else self._ready
        unavailable = None
        if blocked or not ready(session):
            unavailable = "账户、保护或会话未就绪"
        elif not isolated and (not self._progress or self._progress.get("issuedMs") != target):
            unavailable = "缺少本轮已签发预测"
        elif not self.valid(target) or not self.valid(target + REVIEW.step):
            unavailable = "授权不能覆盖下一轮"
        elif not target <= session._now() < target + GRACE:
            unavailable = "错过复评窗口"
        elif not all(book[s]["holding"]["exitAt"] == target for s in due):
            unavailable = "复评时点不一致"
        elif isolated:
            # poll 遇到在途委托会跳过。仅复用已发布并与原完整持仓摘要一致的本格预测。
            exits = self.orders.review_remaining(session, account, initial_book, due, target)
        else:
            exits = self.orders.step(session, account, additional_bps=self.market.additional_bps)
        if exits is None or not ready(session):
            unavailable = unavailable or "未通过本轮行情或风险复核"
            exits = tuple(due)
        groups = {group_of(s) for s in exits if s in book}
        groups.update(group_of(s) for s in due if s not in exits and not may_renew(s))
        exiting = {s for s in due if group_of(s) in groups}
        missing_cover = set()
        kept = set(due) - exiting
        if kept:
            # 整组只提交一次续期检查点，崩溃不能让同组两腿跨格。
            updated = dict(book)
            events = []
            for name in sorted(kept):
                leg = book[name]
                held = leg["holding"]
                now = session._now()
                group = group_of(name)
                mates = [s for s in kept if group_of(s) == group]
                if self.bounded and not portfolio.scoped(account, name).covered(held, now):
                    missing_cover.add(name)
                    exiting.add(name)
                    continue
                if (
                    not group
                    or len(mates) != self.orders.group_size
                    or now >= target + GRACE
                    or (not self.bounded and not portfolio.scoped(account, name).covered(held, now))
                ):
                    exiting.update(kept)
                    unavailable = "续持时限、分组或保护未核实"
                    break
                updated[name] = dict(
                    leg,
                    holding=dict(held, exitAt=target + REVIEW.step),
                    extensions=leg.get("extensions", 0) + 1,
                    **getattr(self.orders, "reviews", {}).get(name, {}),
                    reviewedAt=now,
                )
                events.append(
                    {
                        "kind": "risk",
                        "instId": name,
                        "decisionId": held["decisionId"],
                        "previousExitAt": target,
                        "nextReviewAt": target + REVIEW.step,
                        "reviewedAt": now,
                        "reason": "本轮已核对信号、保护和风险，继续持有一个周期。",
                    }
                )
            else:
                if events:
                    session._save(*events, book=updated)
        if not getattr(self, "bounded", None):
            self._exit(session, account, exiting, "到期后未满足继续持有的条件，只减仓退出。")
            return
        labels = {
            "neutral": "方向信号归零",
            "weak": "信号弱于续持条件",
            "confirmed": "反向信号连续确认",
            "reverse-net": "反向净收益达标",
            "replacement-net": "替代信号覆盖换仓成本",
        }
        for name in sorted(exiting):
            review = getattr(self.orders, "reviews", {}).get(name, {})
            code = review.get("reviewReason") if review.get("lastTarget") == target else None
            reason = unavailable or labels.get(code, "本币预测、报价或续持条件未核实")
            if name in missing_cover:
                reason = "本币保护未核实"
            self._exit(session, account, (name,), reason + "，只减仓退出。")

    def step(self, session, account):
        if self._handled is account or self.closed.is_set():
            return
        if session._active.is_set() and not session._closing.is_set():
            residual = self.orders.residual(session, account)
            if residual:
                self._exit(session, account, residual, "多空仓位不完整，先退出已确认的仓位。")
                return
        if not self._ready(session) or not (self._progress or self.orders.plan):
            return
        target = self.orders.plan["target"] if self.orders.plan else self._progress.get("issuedMs")
        if (
            not target
            or not self.valid(target)
            or (
                (getattr(self, "exploration", None) or getattr(self, "bounded", None))
                and not self.valid(target + REVIEW.step)
            )
            or not target <= session._now() < target + 60_000
        ):
            return
        exits = self.orders.step(session, account, additional_bps=self.market.additional_bps)
        if exits:
            self._exit(session, account, exits, "扣费后预计收益不足，退出这组仓位。")
