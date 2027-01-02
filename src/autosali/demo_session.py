"""仅供本机控制服务调用的同步会话。每个实例使用一个专用的自动提交连接。

控制层在后台串行调用 start(confirmed=True)、tick()、pause()、end(confirmed=True)，
停止后台时总是 close()。snapshot() 只复制内存状态，绝不触发钥匙串或网络访问。
正式包只展示历史研究。固定虚拟实验另行校验用途和用户确认，不从历史概率生成委托。
"""

import hashlib
from collections.abc import Callable
from contextlib import ExitStack, nullcontext
from copy import deepcopy
from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
from pathlib import Path
from threading import Event, RLock
from uuid import uuid4

import psycopg

from . import demo_assessment as assessment
from . import demo_experiment as xp
from . import demo_external_close as external
from . import demo_fault as fault
from . import demo_fifteen as fifteen
from . import demo_pending
from . import demo_portfolio as portfolio
from . import demo_results as results
from . import demo_review as review
from . import demo_scan as market
from . import demo_session_a13 as a13
from . import demo_three as three
from . import demo_three_strategy as exploration
from .demo_experiment_risk import TARGETS
from .demo_history import read_history
from .demo_session_journal import Journal, LostControl
from .demo_session_labels import mature_labels
from .demo_session_orders import (
    QUOTE_MS,
    Account,
    amount,
    intent,
    opening,
    order_event,
    reconcile,
    reduce_only,
    restore,
)
from .demo_session_receipts import ReceiptCheck, accepted, receipt
from .demo_session_signal import MODEL, RESEARCH_ONLY, Decision
from .market import DAY, HOUR
from .models import Side
from .okx import entry_checks
from .okx.demo import DemoAPI, DemoError, EntryCheck, sample_retry
from .okx.wire import DemoKeys, Rejected, check_environment, check_symbol, now_ms, number, timestamp
from .risk.portfolio import Denied
from .settings import data_home
from .strategies.contract import encode, sha
from .updates.payload import PIN

INVALID_DATA = (Rejected, ValueError, TypeError, KeyError, AttributeError, ArithmeticError, OSError)
UNRESOLVED = "委托结果待核实，保留原编号。仅查询委托、成交和持仓，禁止重发。"
PROTECTION_ERROR = "已核实余仓的保护不足，暂停新增并优先处理只减仓退出。"
MODEL_ERROR = "无法核验已安装的 ProvMO 0.1，请先检查模型包。未提交委托。"
PAUSED = "已暂停新增。暂停不代表撤单或平仓，已有委托和仓位仍须核对。"


@dataclass(frozen=True, slots=True, repr=False)
class _Binding:
    api: object
    account: str
    decision: Callable[[], Decision]
    fixture: bool = False
    executor: object | None = None
    experiment: bool = False

    def __post_init__(self):
        if self.experiment and (type(self.api) is not DemoAPI or self.executor is not self.api):
            raise Rejected("虚拟实验须使用专户的同一模拟适配器")
        if self.executor is not None and (
            (not self.fixture and not self.experiment) or self.executor is not self.api
        ):
            raise Rejected("模型用途与执行通道不匹配")

    @property
    def source(self):
        return "fixture" if self.fixture else "okx_demo"

    def validate(self, proof):
        trusted = type(self.api) is DemoAPI
        instant = self.api.account_clock() if trusted else now_ms()
        if (
            proof.get("environment") != "demo"
            or proof.get("source") != self.source
            or proof.get("verified") is not True
            or proof.get("trade_permission") is not True
            or type(proof.get("at_ms")) is not int
            or abs(proof["at_ms"] - instant) >= (1000 if trusted else 30_000)
        ):
            raise Rejected("模拟盘来源、身份、时钟或权限不符")


def _bind(stack: ExitStack, keys: DemoKeys | None, home: Path) -> _Binding:
    # 不接受来自用户请求的 URL、模拟标记、适配器、策略、脚本或模型文件。
    from . import demo_vault
    from .okx.demo import DemoAPI

    keys = keys if keys is not None else demo_vault.load()
    api = stack.enter_context(DemoAPI(keys))
    identity = hashlib.sha256(("AutoSali/okx_demo/" + keys.uid).encode("ascii")).hexdigest()
    return _Binding(api, identity, lambda: read_history(home))


def _empty():
    return {
        "source": "local",
        "state": "paused",
        "sessionId": None,
        "observedAt": now_ms(),
        "lastAccountAt": None,
        "configured": False,
        "verified": False,
        "verifiedAt": None,
        "reason": "尚未启动模拟会话",
        "account": None,
        "model": None,
        "decisions": [],
        "orders": [],
        "fills": [],
        "protection": None,
        "pnl": None,
        "pending": False,
        "hasPosition": False,
        "startedAt": None,
        "finishing": False,
        "series": [],
        "change": None,
        "bills": None,
    }


class DemoSession:
    def __init__(self, conn, keys: DemoKeys | None = None, *, home: Path | None = None):
        self._conn = conn
        self._keys = keys
        self._home = home
        self._research = None
        self._fifteen = None
        self._stack = ExitStack()
        self._model_locked = False
        self._research_model = None
        self._lock = RLock()
        self._active = Event()
        self.public_history = None
        self._binding = None
        self._journal = None
        self._view = _empty()
        self._state = {}
        self._fixture_offset = 0
        self._labels_after = 0
        self._bill_fault = None
        self._bill_retry = self._bill_failures = 0
        self._closing = Event()
        self._plan = None
        self._attempt = 0
        self._retry_at = 0
        self._assess_at = 0
        self._scan = None
        self._last_scan = {}
        self._results = None
        self._strategy = None
        self._stage = "session"
        self._deferred_fault = None
        self._original_legs = set()
        # 仅本进程、本场次。保留已核实开仓的原始意图和终态，用于读取故障后逐笔比对。
        self._entry_proofs = {}
        self._receipt_faults = {}
        self._fast_finish = False
        self._retry_exits = set()
        self._proofs = {}
        self._review = False
        self._rechecks = None
        self._recovery = None

    @property
    def _review(self):
        # 未知写入的锁随持久化原号存在，终态与净仓核实后只归还该号。身份或归属冲突另锁。
        return self._hard_review or any(
            (leg.get("pending") or {}).get("state") == "unknown"
            for leg in self._state.get("book", {}).values()
        )

    @_review.setter
    def _review(self, value):
        self._hard_review = value

    def snapshot(self) -> dict:
        view = deepcopy(self._view)
        view["inFlightCount"] = sum(
            bool(leg.get("pending")) for leg in self._state.get("book", {}).values()
        )
        view["unknownCount"] = sum(
            (leg.get("pending") or {}).get("state") == "unknown"
            for leg in self._state.get("book", {}).values()
        )
        if self._binding and type(self._binding.api) is DemoAPI:
            a = self._binding.api._reader.clock.anchor
            if a:
                view.update(serverOffsetMs=a.offset, clockUncertaintyMs=a.uncertainty)
        if self._rechecks is not None:
            view["readOnlyChecks"] = self._rechecks
        if self._recovery:
            if self._recovery.get("manual"):
                view["canRecover"] = True
            else:
                view["recoveryChecks"] = self._recovery["checks"]
        # 观察日志保留精确阶段，Mac 状态机只接受约定的控制状态。
        view["state"] = {"research_only": "blocked", "recovering": "starting"}.get(
            view["state"], view["state"]
        )
        view["canStart"] = (
            view["verified"]
            and view["state"] == "paused"
            and not view["pending"]
            and not view["hasPosition"]
            and view["account"] is not None
            and not view["finishing"]
        )
        view["canObserve"] = bool(
            self._binding
            and self._binding.executor is None
            and view["verified"]
            and view["account"]
            and not view["finishing"]
            and view["state"] in ("paused", "blocked")
            and not self._active.is_set()
        )
        if view["finishing"]:
            view["state"] = "finishing"
            acct = view.get("account") or {}
            if view.get("threeMinute"):
                book = self._state.get("book", {})
                view["finishRemaining"] = sorted(book)
                view["finishCount"] = self._state.get("finishCount", len(book))
                view["finishElapsedMs"] = max(
                    0, self.timeline_ms() - self._state.get("finishStartedAt", self.timeline_ms())
                )
                view["finishImmediate"] = self._fast_finish and self._active.is_set()
                view["finishIsolated"] = [
                    symbol
                    for symbol, leg in sorted(book.items())
                    if leg.get("issue")
                    or (
                        leg.get("pending")
                        and leg["pending"]["body"]["clOrdId"] in self._receipt_faults
                    )
                ]
            if self._external_legs():
                view["canRetire"] = True
            view["finishStep"] = (
                "receipt"
                if self._state.get("pending")
                or getattr(getattr(self._binding, "api", None), "_unknown", False)
                else "orders"
                if acct.get("openOrders")
                else "position"
                if view["hasPosition"] or self._state.get("book")
                else "stops"
                if acct.get("stops") or self._state.get("openOrders")
                else "second"
                if self._rechecks == 1
                else "recheck"
                if self._rechecks == 0
                else "manual"
                if not view["verified"]
                else "checking"
            )
        # 历史故障留在账本。已结案时不再把上一次复核要求显示为当前锁。
        view["reviewRequired"] = self._review and view["state"] != "ended"
        view["protectionAlerts"] = {
            symbol: leg.get("protectionAlert") or leg["issue"]
            for symbol, leg in self._state.get("book", {}).items()
            if leg.get("protectionAlert") or leg.get("issue")
        }
        if view.get("portfolio"):
            for item in view["portfolio"]["items"]:
                p = self._state.get("book", {}).get(item["instId"], {}).get("pending")
                if p and (report := self._receipt_faults.get(p["body"]["clOrdId"])):
                    item["receiptDiagnostic"] = report.copy()
        view["contract"] = xp.CONTRACT
        view["threeContract"] = exploration.CONTRACT
        view["canExperiment"] = bool(
            view["canStart"]
            and self._binding
            and type(self._binding.api) is DemoAPI
            and not self._closing.is_set()
            and not self._active.is_set()
            and (not view["startedAt"] or view.get("experiment"))
        )
        view["resumeExits"] = bool(
            view.get("threeMinute")
            and self._state.get("book")
            and self._state.get("bookContract") == exploration.CONTRACT
            and view["verified"]
            and view["account"]
            and (
                view["state"] == "paused"
                or (view["finishing"] and not self._closing.is_set() and not self._active.is_set())
            )
        )
        view["canThree"] = bool(
            (view["canStart"] or view["resumeExits"])
            and self._binding
            and type(self._binding.api) is DemoAPI
            and not self._closing.is_set()
            and not self._active.is_set()
            and not self._state.get("exitBlocked")
            and (not view["startedAt"] or view.get("threeMinute"))
        )
        view["canFifteen"] = bool(
            view["canThree"] and (not view["startedAt"] or view.get("horizonSeconds") == 900)
        )
        if view.get("horizonSeconds") == 900:
            view["canThree"] = False
        if view.get("experiment") or view.get("threeMinute"):
            view["canStart"] = view["canObserve"] = False
        return view

    def timeline_ms(self):
        binding = self._binding
        if binding and type(binding.api) is DemoAPI:
            return binding.api.timeline_ms()
        return now_ms()

    def _now(self):
        if self._binding and type(self._binding.api) is DemoAPI:
            return self._binding.api.account_clock()
        return now_ms() + self._fixture_offset

    def _save(self, *events: dict, leg=None, **changes):
        if leg is not None:
            cooldown = changes.pop("cooldown", None)
            changes = portfolio.change(self._state, leg, changes)
            if self._state.get("reviewSha256") == exploration.TRIAL_REVIEW:
                changes.update(
                    review.turnover(
                        self._state, leg, changes["book"], self._capacity, self.timeline_ms()
                    )
                )
            elif self._state.get("reviewSha256") in (exploration.DYNAMIC_REVIEW, fifteen.DYNAMIC):
                changes.update(
                    review.settled_exit(self._state, leg, changes["book"], self.timeline_ms())
                )
            if cooldown:
                changes["cooldowns"] = {
                    **{
                        k: v
                        for k, v in self._state.get("cooldowns", {}).items()
                        if v > self.timeline_ms()
                    },
                    leg: cooldown,
                }
        checkpoint = {**self._state, **changes}
        at = self.timeline_ms()
        records = []
        for data in events:
            item = dict(data)
            if self._state.get("fifteen"):
                item.update(
                    horizon_seconds=900,
                    modelDigest=self._state["fifteen"],
                    experimentSha256=fifteen.CONTRACT
                    if self._state.get("intentRecord")
                    else fifteen.LEGACY,
                )
                if snapshot := self._state.get("intentRecord"):
                    item.update(
                        intentDigest=snapshot["entry"]["digest"],
                        intentLimit=snapshot["limit"],
                        intentRecordDigest=sha(encode(snapshot)),
                        **snapshot.get("options", {}),
                    )
            elif self._view.get("threeMinute"):
                if self._state.get("featureSha256") == three.PUBLIC:
                    item["featureSha256"] = three.PUBLIC
                if self._state.get("reviewSha256") in exploration.REVIEWS:
                    item["reviewSha256"] = self._state["reviewSha256"]
                item.update(exploration.sizing_fields(exploration.target_of(self._state)))
            if self._strategy:
                item.update(exploration.frozen_fields(self._strategy))
                if "experimentSha256" in item:
                    item["experimentSha256"] = exploration.execution(self._strategy)
                if item["kind"] == "session":
                    item["requestedLimit"] = self._state["strategyRecord"]["strategy"].get(
                        "strategyLimit", 1
                    )
                    item["ruleVersion"] = exploration.NAMES[exploration.execution(self._strategy)]
            if self._view.get("unifiedBuild") and (
                item["kind"] == "session" or "modelSha256" in item
            ):
                item.update(
                    unifiedBuild=self._view["unifiedBuild"],
                    unifiedSha256=self._view["unifiedSha256"],
                )
            if self._binding.fixture:
                item["source"] = "fixture"
            item.setdefault("source", "local")
            if item["kind"] == "decision":
                item["predictionKind"] = a13.timing(item, at)
            if item["kind"] == "fill" and self._view.get("threeMinute"):
                original = self._state.get("book", {}).get(item["instId"], {})
                item.update(results.fill_metrics(item, original.get("face")))
                pending = original.get("pending")
                if pending and pending["body"].get("clOrdId") == item.get("clOrdId"):
                    item["reduceOnly"] = pending["body"]["reduceOnly"]
                elif (
                    not pending
                    and original.get("holding")
                    and item["decisionId"] == original["holding"]["decisionId"]
                ):
                    item["reduceOnly"] = True
            if item["kind"] in ("decision", "order", "fill"):
                item["a13"] = a13.check(item, at)
            if item["kind"] == "account":
                # 有持仓时，保护单另行核验。保护单本身不代表原委托仍在途。
                checkpoint["openOrders"] = bool(
                    item["openOrders"] or (item["stops"] and not item["positions"])
                )
                checkpoint["hasPosition"] = bool(item["positions"])
            records.append(item)
        before = self._stage
        self._stage = "database"
        self._journal.record(at, checkpoint, *records)
        if self._research is not None:
            self._research.events(records, at)
        if self._results and self._results.sid == self._journal.session_id:
            for row in records:
                self._results.record(row)
        self._stage = before
        self._state = checkpoint
        view = {
            **self._view,
            "observedAt": at,
            "pending": bool(checkpoint["pending"] or checkpoint.get("openOrders")),
            "hasPosition": bool(checkpoint["holding"] or checkpoint.get("hasPosition")),
            "finishing": bool(checkpoint.get("finishing")),
        }
        # 只投影已落账的最近计划，不暴露委托参数，也不将其视为成交。
        if view.get("pairVersion") and (plan := changes.get("flowPair")):
            view["pairSignals"] = [
                {key: row[key] for key in ("instId", "side", "targetStart", "decisionId")}
                for row in plan["legs"]
            ]
        for event in records:
            item = dict(event, at=at)
            kind = item["kind"]
            if kind == "session":
                view.update(state=item["state"], reason=item["reason"])
            elif kind == "account":
                view.update(
                    account=item,
                    lastAccountAt=item.get("sampledAt", at),
                    accountReadMs=item.get("accountReadMs"),
                )
                view["pnl"] = {k: item.get(k) for k in ("upl", "realizedPnl", "fees", "fundingFee")}
            elif kind in ("decision", "order", "fill"):
                view[kind + "s"] = [item, *view[kind + "s"]][:20]
        self._view = view

    def _status(self, state, reason, *events, retired=None):
        changes = {}
        if state == "ended":
            changes["finishing"] = False
            if retired:
                changes.update(book={}, pending=None, holding=None, externalClose=retired)
        elif self._state.get("finishing"):
            state = "finishing"
        event = {"kind": "session", "state": state, "reason": reason, "model": self._view["model"]}
        # model 是恢复协议标识。展示版本只来自本场已确认的清单。
        pair = (self._state.get("intentRecord") or {}).get("pair")
        if pair and pair["manifest"] == self._state.get("fifteen"):
            event["pairVersion"] = pair["version"]
        if self._view.get("startedAt"):
            event["startedAt"] = self._view["startedAt"]
        if self._view.get("experiment"):
            event.update(
                experimentSha256=xp.CONTRACT,
                modelDigest=PIN,
                modelSha256=xp.WEIGHTS,
                manifestSha256=xp.MANIFEST,
                ruleVersion="1.0",
                nextTargetAt=self._view["nextTargetAt"],
            )
        if self._state.get("fifteen"):
            event.update(
                horizon_seconds=900,
                ruleVersion=self._state.get("intentRecord", {})
                .get("entry", {})
                .get("rule", {})
                .get("version", "900.v1"),
            )
        elif self._view.get("threeMinute"):
            event.update(**three.IDENTITY, experimentSha256=exploration.CONTRACT, ruleVersion="3.0")
        self._save(*events, event, **changes)

    def _fault(self, exc, stage, *, pending=False, blocking=False, read_hold=False):
        previous = self._view.get("fault")
        if previous and previous.get("instId") != getattr(
            exc, "unsent_symbol", getattr(exc, "market_symbol", None)
        ):
            previous = None
        # 已证明未发送的本币不能借用另一币的在途标志；原委托仍单独按原号核对。
        unsent_symbol = getattr(exc, "unsent_symbol", None)
        row = fault.details(
            exc, stage, self.timeline_ms(), previous, pending=pending and not unsent_symbol
        )
        if (
            row["faultPending"]
            and self._view.get("threeMinute")
            and not read_hold
            and not (stage in ("account", "recheck") and self._retryable_read(exc))
        ):
            self._review = True
        # 不能让附属账单/行情的警告覆盖仍须手工处理的阻断。
        if (
            blocking
            or self._view["verified"]
            and self._rechecks is None
            and self._view["state"] != "blocked"
        ):
            self._view["fault"] = row
        symbol = unsent_symbol or (
            getattr(exc, "market_symbol", None) if stage in ("market", "protect", "risk") else None
        )
        if symbol:
            row["instId"] = check_symbol(symbol)
        if not read_hold or row["faultCount"] in (1, 3) or row["faultCount"] % 10 == 0:
            self._save({"kind": "error", "reason": fault.message(row), **row})
        return row

    def _flat_before(self):
        return (
            not self._closing.is_set()
            and not self._view["pending"]
            and not self._view["hasPosition"]
            and not any(
                self._state.get(k)
                for k in (
                    "pending",
                    "holding",
                    "openOrders",
                    "hasPosition",
                    "book",
                    "exitBlocked",
                    "finishing",
                )
            )
        )

    def _read_account(self):
        closing = bool(self._state.get("finishing"))
        proof = None
        if (
            self._recovery
            or self._rechecks is not None
            or (closing and not self._state.get("book") and not self._state["pending"])
        ):
            self._stage = "recheck"
            proof = self._binding.api.verify()
            self._binding.validate(proof)
            self._fixture_offset = (
                0 if type(self._binding.api) is DemoAPI else proof["at_ms"] - now_ms()
            )
            if abs(self._fixture_offset) > 1000:
                raise DemoError("clock", "校时失败")
        self._stage = "account"
        account = Account.read(self._binding.api, self._now, self._binding.source)
        if proof is not None and not (self._recovery or {}).get("manual"):
            self._view["verifiedAt"] = proof["at_ms"]
        if self._rechecks is not None:
            if not closing and (not self._flat_before() or not account.flat()):
                self._rechecks = None
                self._block("复核发现未认领仓位或委托，须手动核对。")
            elif (
                closing
                and (not account.flat() or self._outstanding())
                and not (
                    self._view.get("threeMinute")
                    and self._state.get("book")
                    and self._state.get("bookContract") == exploration.CONTRACT
                )
            ):
                self._rechecks = 0
            else:
                self._rechecks += 1
                if self._rechecks >= 2:
                    self._rechecks = None
                    self._view["verified"] = True
                    self.request_pause()
                    if closing and self._state.get("book"):
                        # 仅放开本人重新确认收尾的入口。API 保持暂停，绝不自动恢复写权限。
                        self._closing.clear()
                    events = []
                    if self._view.get("fault"):
                        row = dict(self._view["fault"], faultRecovered=self.timeline_ms())
                        self._view["fault"] = row
                        events.append(
                            {"kind": "error", "reason": "只读核验已恢复，未恢复执行授权。", **row}
                        )
                    self._status(
                        "finishing" if closing else "paused",
                        "连续两次只读核验通过，执行仍暂停。",
                        *events,
                    )
        self._stage = "receipt"
        return account

    def _external_legs(self):
        view, state = self._view, self._state
        acct = view.get("account") or {}
        book = state.get("book", {})
        if (
            not self._binding
            or type(self._binding.api) is not DemoAPI
            or self._active.is_set()
            or self._binding.api._running
            or self._recovery
            or not view.get("verified")
            or not view.get("threeMinute")
            or not state.get("finishing")
            or not 1 <= len(book) <= 5
            or state.get("bookContract") != exploration.CONTRACT
            or state["holding"] is not True
            or state.get("exitBlocked")
            or acct.get("positions") != []
            or acct.get("openOrders") != 0
            or acct.get("stops") != 0
        ):
            return None
        legs = []
        for symbol, leg in sorted(book.items()):
            rejected = bool(
                not leg.get("pending")
                and leg.get("exitBlocked")
                and leg.get("report") == "rejected"
                and leg.get("rejectedExit")
            )
            p = leg["rejectedExit"] if rejected else (leg.get("pending") or {})
            body = p.get("body") or {}
            report = self._receipt_faults.get(body.get("clOrdId"), {})
            if not (
                (
                    (rejected and p.get("state") == "rejected")
                    or (
                        p.get("state") == "unknown"
                        and report.get("faultCode") == "51603"
                        and report.get("faultEndpoint") == "ORDER"
                    )
                )
                and not p.get("ordId")
                and leg.get("holding")
                and body.get("instId") == symbol
                and body.get("reduceOnly") is True
            ):
                return None
            legs.append({**leg, "pending": p} if rejected else leg)
        return legs

    def retire(self, *, confirmed=False):
        """本人确认手动平仓后，仅只读核对并归档。不可恢复执行或补发。"""
        with self._lock:
            legs = self._external_legs()
            if confirmed is not True or not legs:
                raise Rejected("不具备只读结案条件")
            self._journal.check()
            try:
                first = external.proofs(self._binding, legs, self._journal.session_id)
                if first != external.proofs(self._binding, legs, self._journal.session_id):
                    raise external.Incomplete("两次独立核验结果不一致。")
            except external.Incomplete as exc:
                self._view["retireIssue"] = str(exc)
                self._save({"kind": "risk", "reason": str(exc)})
                return self.snapshot()
            self._journal.check()
            if self._external_legs() != legs:
                raise Rejected("收尾状态已变化")
            reason = "已核实独立手动平仓。原请求按原拒绝或未知状态保留。仅结束本机场次，不重发。"
            # 唯一事务包含原编号审计、结束事件和检查点。原 API 未决标记随关闭释放，
            # 不调用 _terminal_verified，不产生策略成交，不授予新会话执行权。
            if self._state.get("fifteen"):
                fifteen.finish_labels(self)
            self._status(
                "ended",
                reason,
                *(
                    {
                        "kind": "risk",
                        "instId": row["instId"],
                        "decisionId": leg["pending"]["decisionId"],
                        "reason": reason,
                    }
                    for row, leg in zip(first, legs, strict=True)
                ),
                retired=first[0] if len(first) == 1 else {"legs": first},
            )
            self._release()
            self._view.update(
                verified=False, portfolio=None, protection=None, experimentStatus=reason
            )
            self._view.pop("retireIssue", None)
            return self.snapshot()

    def _outstanding(self):
        return bool(
            self._state.get("book")
            or self._state["pending"]
            or self._state["holding"]
            or getattr(self._binding.api, "_unknown", False)
            or getattr(self._binding.api, "_unresolved_ids", None)
        )

    def _finish_flat(self, account):
        if self._outstanding() or not account.flat() or not self._view["verified"]:
            return self.snapshot()
        self._journal.check()
        self.request_pause()
        if self._view.get("threeMinute") and not self._state.get("fifteen"):
            # 标签读取没有执行权，绝不等待不受控的网络请求。
            try:
                late = three.final_labels(self._binding.api, self._journal, self.timeline_ms())
            except LostControl:
                raise
            except (*INVALID_DATA, RuntimeError) as exc:
                self._fault(exc, "market")
                late = []
            if late:
                self._save(*late)
        return self.end(confirmed=True)

    def _block(self, reason):
        self._active.clear()
        self._plan = None
        self._binding.api.pause()
        if self._view["state"] == "blocked" and self._view["reason"] == reason:
            return
        self._view = {**self._view, "state": "blocked", "reason": reason}
        self._status("blocked", reason, {"kind": "error", "reason": reason})

    def start(self, *, confirmed: bool = False, model: str = MODEL) -> dict:
        if confirmed is not True or model != MODEL:
            raise Rejected("须在本机确认模拟会话和模型")
        return self._open(model=model)

    def connect(self, expected: str | None = None) -> dict:
        """用户主动验证专户。只轮询账户，不加载模型、不授予委托权限。"""
        return self._open(model=None, expected=expected)

    def research(self, cancelled: Event, *, include_model: bool = True) -> dict:
        """用户启动已核实的专户观察。可另读包内历史样本，模型不获得账户或网络。"""
        with self._lock:
            binding = self._binding
            mode = "canStart" if include_model else "canObserve"
            if not binding or binding.executor is not None or not self.snapshot()[mode]:
                raise Rejected("当前不能启动研究")
            self._journal.check()
            proof = binding.api.verify()
            binding.validate(proof)
            self._fixture_offset = (
                0 if type(self._binding.api) is DemoAPI else proof["at_ms"] - now_ms()
            )
            self._active.set()
            if cancelled.is_set():
                return self.pause()
            if not self._view["startedAt"]:
                self._view.update(startedAt=self.timeline_ms(), series=[])
            self._view.update(model=MODEL if include_model else None, verifiedAt=proof["at_ms"])
            self._status("observing", "运行中，仅观察模拟专户。等待适用的模型和信号。")
            if include_model and self._view["decisions"]:
                self._status("research_only", RESEARCH_ONLY)
            return self.tick()

    def _pin_model(self):
        from .local import exclusive
        from .updates import model_library, unified

        if self._home is not None and not self._model_locked:
            self._stack.enter_context(exclusive(self._home, unified.LOCK))
            self._model_locked = True
            try:
                self._research_model = model_library.active(self._home)
            except (ValueError, OSError, KeyError, TypeError, RecursionError):
                # 研究对照不可用时不影响保护或旧模型。
                self._research_model = None
            if unified.state(self._home) == unified.PACKAGE:
                self._view["unifiedBuild"] = unified.BUILD
                self._view["unifiedSha256"] = unified.PACKAGE

    def experiment(self, cancelled):
        """GUI 显式确认个人模拟实验后才取得运行权。没有外部指令、脚本或账户切换入口。"""
        with self._lock:
            binding = self._binding
            if not self.snapshot()["canExperiment"] or cancelled.is_set():
                raise Rejected("实验启动条件未满足")
            self._journal.check()
            self._pin_model()
            try:
                xp.check_model(self._home or data_home())
            except INVALID_DATA:
                self._block(MODEL_ERROR)
                return self.snapshot()
            proof = binding.api.start()
            binding.validate(proof)
            self._binding = replace(binding, executor=binding.api, experiment=True)
            self._active.set()
            if cancelled.is_set():
                return self.pause()
            if not self._view["startedAt"]:
                self._view.update(startedAt=self.timeline_ms(), series=[], decisions=[])
            self._assess_at = 0
            self._labels_after = self.timeline_ms() + 60_000
            self._view.update(
                model=MODEL,
                verifiedAt=proof["at_ms"],
                experiment=True,
                experimentStatus="正在回读已确认行情，启动不强制成交。",
                assessment=None,
                nextTargetAt=xp.target(self.timeline_ms()),
            )
            self._status("running", "已确认仅使用模拟虚拟资金。立即评估，未满足日频条件不下单。")
            return self.tick()

    @property
    def _capacity(self):
        if self._state.get("fifteen"):
            return self._state.get("intentRecord", {}).get("limit", 1)
        return self._strategy.positions if self._strategy else portfolio.MAX_COINS

    def _freeze(self, identity):
        from .strategies.library import StrategyLibrary

        previous = self._state.get("strategyRecord")
        if self._view["startedAt"] and (previous or {}).get("strategy") != identity:
            raise Rejected("恢复时须确认原策略")
        if identity is None:
            return None
        account = Account.read(self._binding.api, self._now, self._binding.source)
        return StrategyLibrary(self._home or data_home()).freeze(
            identity=identity,
            view=dict(self.snapshot(), environment="demo", orderAccess=False),
            confirmed=True,
            risk_verified=account.flat() and self._flat_before() and not self._binding.api._running,
            horizon_seconds=180,
            resume_record=previous,
        )

    def pair_minute(
        self,
        cancelled,
        *,
        version,
        manifest,
        seats,
        confirmed=False,
        fast_finish=False,
        historical=False,
        choice=None,
    ):
        """仅显式确认的本机模拟专户。恢复有仓场次只允许查原单、保护和退出。"""
        from .demo_pair import INVALID, PairRun, identity

        with self._lock:
            status = self.snapshot()
            prior = self._state.get("intentRecord") or {}
            binding = self._binding
            if (
                confirmed is not True
                or type(fast_finish) is not bool
                or type(historical) is not bool
                or (historical and (status["startedAt"] or fast_finish))
                or not status["canFifteen"]
                or type(seats) is not int
                or not (1 if choice else 2) <= seats <= 5
                or self._strategy
                or cancelled.is_set()
                or not binding
                or binding.fixture
                or type(binding.api) is not DemoAPI
                or binding.api._source != "okx_demo"
                or self._closing.is_set()
                or self._active.is_set()
                or (self._state.get("finishing") and not fast_finish)
                or status["resumeExits"] != fast_finish
            ):
                raise Rejected(INVALID)
            if status["startedAt"] and (
                identity(prior)
                != {
                    "pairVersion": version,
                    "pairManifest": manifest,
                    "pairHistorical": status.get("pairHistorical", False),
                    **({"moduleChoice":choice} if choice else {}),
                }
                or prior["limit"] != seats
                or self._state.get("fifteen") != manifest
            ):
                raise Rejected(INVALID)
            self._journal.check()
            if fast_finish:
                if not status["startedAt"] or not self._state.get("book"):
                    raise Rejected(INVALID)
                proof = binding.api.start()
                binding.validate(proof)
                self._binding = replace(binding, executor=binding.api, experiment=True)
                self._active.set()
                if cancelled.is_set():
                    return self.pause()
                return self.finish(immediate=True)

            if not self._flat_before() or self._review or binding.api._unknown:
                raise Rejected(portfolio.UNVERIFIED)
            if status["startedAt"]:
                historical = identity(prior).get("pairHistorical", False)
            if not status["startedAt"] and choice is None:
                from .strategies.modules import Library

                if Library().snapshot()[1] is not None:
                    raise Rejected("已选择独立策略，请核对选择后启动")
            run = PairRun(
                historical=historical,
                api=binding.api,
                version=version,
                manifest=manifest,
                seats=seats,
                root=(self._home or data_home()) / "pair-monitor",
                **({"choice":choice} if choice else {}),
            )
            try:
                if status["startedAt"] and prior != run.record(status["startedAt"]):
                    raise Rejected(INVALID)
                if cancelled.is_set() or self._closing.is_set():
                    raise Rejected(INVALID)
                self._journal.check()
                if not Account.read(binding.api, self._now, binding.source).flat():
                    raise Rejected(portfolio.UNVERIFIED)
                proof = binding.api.start(fifteen=run, public_input=True, target_percent=run.target)
                binding.validate(proof)
                if cancelled.is_set() or self._closing.is_set():
                    run.close()
                    return self.pause()
                if not status["startedAt"]:
                    self._view.update(startedAt=self.timeline_ms(), series=[], decisions=[])
                record = run.record(self._view["startedAt"])
                self._state.update(
                    intentRecord=record,
                    fifteen=manifest,
                    fifteenFirst=run.binding.first,
                    fifteenUntil=run.binding.until,
                    flowPair=None,
                    **run.settings,
                )
                self._view.update(
                    threeMinute=True,
                    horizonSeconds=900,
                    fifteenDigest=manifest,
                    fifteenFirst=run.binding.first,
                    fifteenUntil=run.binding.until,
                    intentPolicy={**run.rule.entry(), "limit": seats},
                    model=fifteen.MODEL,
                    verifiedAt=proof["at_ms"],
                    experimentStatus="正在准备行情数据，暂不开仓。",
                    pairWarmKnown=False,
                    pairMature=0,
                    pairHistory=0,
                    pairRequired=96,
                    **identity(record),
                    **run.settings,
                )
                self._binding = replace(binding, executor=binding.api, experiment=True)
                self._fifteen = run
                self._active.set()
                self._status("running", "已启动模拟交易，每轮检查行情、仓位保护和预算。")
                try:
                    from .market_observer import Observer

                    run.market.observer = Observer(
                        self._home or data_home(), run.market._feed.clock_view
                    )
                except Exception:  # noqa: BLE001, S110 - 采集不可用时，管理窗口单独报告。
                    pass
            except BaseException:
                run.close()
                binding.api.pause()
                self._active.clear()
                raise
            if cancelled.is_set() or self._closing.is_set():
                return self.pause()
            return self.tick()

    def fifteen_minute(
        self,
        cancelled,
        digest,
        *,
        policy_digest=None,
        seats=None,
        fast_finish=False,
        mode=None,
        target_percent=0,
    ):
        from .strategies.library import StrategyLibrary
        from .updates.deployment import load

        with self._lock:
            status = self.snapshot()
            if not status["canFifteen"] or cancelled.is_set() or self._strategy:
                raise Rejected("15 分钟官方模拟启动条件不符")
            resume = status["resumeExits"]
            if (self._state.get("intentRecord") or {}).get("pair"):
                raise Rejected("配对场次请从原配对入口恢复收尾")
            if status["startedAt"] and self._state.get("fifteen") != digest:
                raise Rejected("原场次不得切换部署模型")
            self._journal.check()
            binding = self._binding
            settings = fifteen.options(mode, target_percent)
            if resume:
                if settings or policy_digest is not None or seats is not None:
                    raise Rejected(fifteen.INVALID)
                proof = binding.api.start()
                run = None
            else:
                if not policy_digest or type(seats) is not int:
                    raise Rejected(fifteen.INVALID)
                home = self._home or data_home()
                prior = self._state.get("intentRecord")
                policy = StrategyLibrary(home).policy(
                    policy_digest, resume=bool(status["startedAt"])
                )
                if (
                    not self._flat_before()
                    or not Account.read(binding.api, self._now, binding.source).flat()
                ):
                    raise Rejected(portfolio.UNVERIFIED)
                now = self.timeline_ms()
                deployment = load(home, digest, now)
                run = fifteen.Run(
                    deployment,
                    policy,
                    seats,
                    now,
                    mode=mode,
                    target_percent=target_percent,
                    home=None if binding.fixture else home,
                )
                if self.public_history and not binding.fixture:
                    # 只移交已确认的匿名分钟线和计算状态。清单、资格、报价和策略独立重验。
                    run.market.series, run.market.pages, run.market.previous = self.public_history
                if (
                    run.snapshot.capability.digest != digest
                    or run.snapshot.capability.grid.seconds != 900
                    or run.snapshot.capability.scope != "okx-demo"
                ):
                    raise Rejected(fifteen.INVALID)
                if status["startedAt"] and prior != run.record(status["startedAt"]):
                    raise Rejected("原场次不得切换策略、席位、复评或预算")
                if not run.snapshot.valid(run.next):
                    raise Rejected("模型或策略不覆盖下一目标，不能启动")
                if run.snapshot.capability.universe != "okx-demo-linear-usdt-swaps" and seats > len(
                    run.snapshot.capability.native + run.snapshot.capability.extrapolated
                ):
                    raise Rejected("席位超过签名模型声明的范围")
                proof = binding.api.start(
                    fifteen=run, public_input=True, target_percent=target_percent
                )
            binding.validate(proof)
            self._binding = replace(binding, executor=binding.api, experiment=True)
            self._active.set()
            if cancelled.is_set() or self._closing.is_set():
                return self.pause()
            if resume:
                return self.finish(immediate=fast_finish)
            if not status["startedAt"]:
                self._view.update(startedAt=self.timeline_ms(), series=[], decisions=[])
            self._state["intentRecord"] = run.record(self._view["startedAt"])
            self._state.update(settings)
            self._view.update(settings)
            self._state.update(
                fifteen=digest,
                fifteenFirst=run.snapshot.capability.first,
                fifteenUntil=run.snapshot.capability.until,
            )
            self._fifteen = run
            self._view.update(
                threeMinute=True,
                horizonSeconds=900,
                fifteenDigest=digest,
                fifteenFirst=run.snapshot.capability.first,
                fifteenUntil=run.snapshot.capability.until,
                intentPolicy={**policy.entry(), "limit": seats},
                model=fifteen.MODEL,
                verifiedAt=proof["at_ms"],
                experimentStatus=fifteen.WAIT,
            )
            self._status("running", "15 分钟官方模拟探索，外推未经原生训练，未验证扣费后优势。")
            return self.tick()

    def three_minute(
        self,
        cancelled,
        *,
        identity=None,
        target_percent=0,
        rolling=False,
        public_input=False,
        cost_aware=False,
        trial=False,
        dynamic=False,
        fast_finish=False,
    ):
        with self._lock:
            binding = self._binding
            resume = self.snapshot()["resumeExits"]
            feature = three.PUBLIC if public_input else None
            if (
                type(public_input) is not bool
                or (resume and public_input)
                or (
                    not resume
                    and self._view.get("startedAt")
                    and self._state.get("featureSha256") != feature
                )
            ):
                raise Rejected("原场次行情来源不可更换")
            policy = (
                exploration.DYNAMIC_REVIEW
                if dynamic
                else exploration.TRIAL_REVIEW
                if trial
                else exploration.COST_REVIEW
                if cost_aware
                else exploration.REVIEW
                if rolling
                else None
            )
            if (
                type(rolling) is not bool
                or type(cost_aware) is not bool
                or type(trial) is not bool
                or type(dynamic) is not bool
                or (dynamic and trial)
                or ((trial or dynamic) and not cost_aware)
                or (cost_aware and not rolling)
                or (resume and rolling)
                or (
                    not resume
                    and self._view.get("startedAt")
                    and self._state.get("reviewSha256") != policy
                )
            ):
                raise Rejected("续持规则与原场次不符")
            if not self.snapshot()["canThree"] or cancelled.is_set():
                raise Rejected("三分钟模拟实验启动条件不符")
            self._journal.check()
            if not resume:
                self._pin_model()
            try:
                if not resume:
                    observed_model = three.load(self._home or data_home())
            except INVALID_DATA:
                raise DemoError("three_model", "三分钟研究包未核实") from None
            if (
                type(target_percent) is not int
                or target_percent not in (*TARGETS, exploration.FULL)
                or (resume and target_percent)
                or (
                    not resume
                    and self._view["startedAt"]
                    and target_percent != exploration.target_of(self._state)
                )
            ):
                raise Rejected("本场资金预算不匹配")
            frozen = self._strategy if resume else self._freeze(identity)
            if not resume and frozen and frozen.identity != identity:
                raise Rejected("所选策略身份或席位与核实结果不符")
            proof = (
                binding.api.start(
                    strategy=frozen, target_percent=target_percent, public_input=public_input
                )
                if not resume
                else binding.api.start(strategy=frozen)
            )
            binding.validate(proof)
            self._binding = replace(binding, executor=binding.api, experiment=True)
            self._active.set()
            if cancelled.is_set() or self._closing.is_set():
                return self.pause()
            if not self._view["startedAt"]:
                self._view.update(startedAt=self.timeline_ms(), series=[], decisions=[])
            self._strategy = frozen
            if not resume:
                self._journal.feature = feature
                self._state["featureSha256"] = self._view["featureSha256"] = feature
                self._state["reviewSha256"] = self._view["reviewSha256"] = policy
                for record in (self._state, self._view):
                    record.pop("fullBudget", None)
                    record.pop("sizingSha256", None)
                    record.update(exploration.sizing_fields(target_percent))
                self._review = False
            if frozen:
                self._view["strategy"] = frozen.view
                self._state["strategyRecord"] = {
                    "startedAt": self._view["startedAt"],
                    "strategy": frozen.identity,
                    "entry": frozen.rule.entry(),
                }
            self._assess_at = 0
            self._view.update(
                threeMinute=True,
                threePoints=[],
                scanRows=[],
                scanQueued=[],
                scanWaiting=[],
                threeScan=None,
                model=three.MODEL,
                verifiedAt=proof["at_ms"],
                nextThreeAt=None,
            )
            if resume:
                return self.finish(immediate=fast_finish)
            if not binding.fixture and self._research is None:
                from .provmo3m.capture import start

                self._research = start(self._home or data_home(), observed_model)
                binding.api._research_record = self._research
            self._status("running", "三分钟组合实验运行中。逐币评估，核对组合预算。")
            return self.tick()

    def _three_step(self, account):
        self._stage = "market"
        at = self.timeline_ms()

        def active():
            return self._active.is_set() and not self._closing.is_set()

        if not active():
            return
        new = at >= self._assess_at
        if not new and (not self._scan or (self._scan.done and not self._scan.waiting)):
            # 已退出当前币池的合约仍可用公开行情补记到期标签，无须重新评分。
            if (
                self._scan
                and self._scan.due
                and account.flat()
                and not self._view["pending"]
                and self._assess_at - at > 5000
            ):
                labels = list(
                    three.closing_labels(
                        self._binding.api,
                        self._journal,
                        at,
                        pending=self._scan.due,
                        on_fault=self._fault,
                    )
                )
                if labels:
                    self._save(*labels)
            return
        if not self._binding.experiment or self._binding.executor is not self._binding.api:
            raise Rejected("运行中模型用途发生变化")
        if new:
            self._interrupt_scan()
            self._scan = None
            self._assess_at = at + three.STEP
            self._view.update(
                threePoints=[],
                nextThreeAt=self._assess_at,
                threeScan=None,
                scanRows=[],
                scanQueued=[],
                scanWaiting=[],
                publicFilters={},
            )
        try:
            model = three.load(self._home or data_home())
        except INVALID_DATA as exc:
            self._fault(exc, "model")
            self._scan = None
            self._skip("模型校验失败，暂停新增，保留原仓退出检查。")
            return
        api = self._binding.api
        if new:
            try:
                self._scan, events = market.Scan.start(at, api, self._journal, self._last_scan)
            except DemoError as exc:
                if exc.kind not in ("validation", "protocol", "network", "timeout", "rate_limit"):
                    raise
                self._fault(exc, "market")
                message = market.STATUSES["unavailable"]
                self._save(
                    {
                        "kind": "risk",
                        "predictionKind": "three_scan",
                        "scanAt": at,
                        "scanStatus": "unavailable",
                        "reason": message,
                        "experimentSha256": exploration.CONTRACT,
                    }
                )
                self._view["experimentStatus"] = message
                return
            if events:
                self._save(*events)
        scan = self._scan
        dynamic = self._state.get("reviewSha256") == exploration.DYNAMIC_REVIEW
        book = self._state.get("book", {})
        exits = self._state.get("settledExits", {}) if dynamic else {}
        # 平仓在途仍预占原席。只让新币候选排队，核清前不批准、不提交。
        releasing = dynamic and any(
            leg.get("pending") and leg["pending"]["body"]["reduceOnly"] for leg in book.values()
        )
        self._view["publicFilters"] = scan.public_skips
        rows, events, qualified = [], [], []
        started = self.timeline_ms()
        batch = market.BATCH
        anchor = started // three.BAR * three.BAR
        # 同一批次用同一个已闭合分钟锚点。接近边界时仅推迟扫描，不阻塞保护/收尾。
        scanning = not scan.waiting and scan.queue and not scan.done and active()
        if (
            scanning
            and started - scan.at < market.WINDOW_MS
            and started - anchor >= three.BAR - 2200
        ):
            self._view.update(scan.panel())
            return
        if api.features and scanning:
            from itertools import islice

            from .okx.features import BATCH

            batch = BATCH
            symbols = [
                x
                for x in islice(scan.queue, batch)
                if scan.recent.get(x, {}).get("targetEnd", 0) <= anchor
            ]
            if symbols and started - scan.at < market.WINDOW_MS:
                api.features.prepare(symbols, anchor)
        # 已核实上笔终态后先检查同轮候选，避免后续行情请求耗尽有效入场窗口。
        while not scan.waiting and not scan.done and scan.queue and active() and len(rows) < batch:
            stamp = started
            current = self.timeline_ms()
            if (
                current - scan.at >= market.WINDOW_MS
                or current >= anchor + three.BAR
                or (not api.features and current - started >= market.SLICE_MS)
            ):
                break
            symbol = scan.queue.popleft()
            prior = scan.recent.get(symbol)
            due = scan.due.get(symbol, ())
            row, records = three.assess(
                api,
                model,
                symbol,
                stamp,
                prior,
                self._binding.fixture,
                due=due,
                extrapolate=True,
                on_fault=self._fault,
            )
            gap = row.get("gapReason")
            retry = gap in ("bar_rollover", "bar_anchor") or (
                not api.features and gap in ("unconfirmed", "incomplete", "discontinuous")
            )
            if (
                retry
                and symbol not in scan.retried
                and self.timeline_ms() - scan.at + 3000 < market.WINDOW_MS
            ):
                # 每个币每轮至多重新排队一次。丢弃旧窗口，不复用旧时刻、不补未来数据。
                scan.retried.add(symbol)
                scan.queue.appendleft(symbol)
                events.append(
                    {
                        "kind": "risk",
                        "instId": symbol,
                        "scanAt": scan.at,
                        "reason": three.GAPS[gap] + "本轮将按新时刻复核一次。",
                    }
                )
                break
            self._last_scan[symbol] = scan.at
            scan.visited += 1
            row.update(
                modelDomain=market.domain(symbol),
                scanAt=scan.at,
                experimentSha256=exploration.CONTRACT,
            )
            if records and "probabilityUp" in row:
                p = number(row["probabilityUp"])
                r = number(row["expectedReturnBps"], signed=True)
                _, spread, quoted = scan.prices[symbol]
                row.update(
                    decisionId=uuid4().hex,
                    side=self._strategy.compare(p, r)[0]
                    if self._strategy
                    else exploration.direction(p, r),
                    comparisonSide=exploration.direction(p, r, comparison=True),
                    spreadBps=format(spread, ".10f"),
                    quoteAt=quoted,
                )
                if self._strategy:
                    row.update(
                        **exploration.frozen_fields(self._strategy),
                        experimentSha256=exploration.execution(self._strategy),
                    )
                if target := exploration.target_of(self._state):
                    row.update(exploration.sizing_fields(target))
                row.update(market.shadows(r, Decimal(row["spreadBps"])))
                leg = self._state.get("book", {}).get(symbol, {})
                if leg.get("holding") and not leg.get("pending"):
                    row["positionDecision"] = "hold"
                if row["side"] == "flat":
                    row.update(reason="概率或收益方向未达条件，目标空仓。")
                elif not active():
                    row.update(reason="已暂停或收尾，不再入场。")
                elif symbol in self._state.get("book", {}):
                    row.update(reason="本币已有仓位或在途委托，不加仓。")
                elif len(book) >= self._capacity and not releasing:
                    row.update(reason=portfolio.SEATS_FULL)
                    if self._state.get("reviewSha256") in exploration.COST_POLICIES:
                        review.compare_seat(row, self._state["book"])
                elif self._state.get("reviewSha256") == exploration.TRIAL_REVIEW and row[
                    "targetStart"
                ] < self._state.get("restUntil", {}).get(symbol, 0):
                    scan.rest_reason = review.WAIT_SYMBOL
                    row.update(reason=review.WAIT_SYMBOL)
                elif stamp < max(
                    self._state.get("threeCooldown", 0),
                    self._state.get("cooldowns", {}).get(symbol, 0),
                ):
                    row.update(reason="上次模拟意图仍在冷却期。")
                else:
                    row.update(reason="本批候选待复核。")
                    qualified.append(row)
            if records and "probabilityUp" in row:
                scan.due.pop(symbol, None)
            events.extend(records)
            rows.append(row)
        current_fault = self._view.get("fault")
        if (
            current_fault
            and current_fault["faultStage"] == "market"
            and not current_fault["faultRecovered"]
            and any(
                (
                    current_fault["faultEndpoint"] in ("CANDLES", "LOCAL")
                    and x["instId"] == current_fault.get("instId")
                    and "probabilityUp" in x
                    and not x.get("reused")
                )
                or (
                    current_fault.get("instId") is None
                    and current_fault["faultEndpoint"] in ("PUBLIC", "PRODUCTS", "TICKERS")
                    and new
                )
                for x in rows
            )
        ):
            recovered = dict(current_fault, faultRecovered=self.timeline_ms())
            self._view["fault"] = recovered
            events.append({"kind": "error", "reason": "对应行情读取已恢复。", **recovered})
        events.extend(scan.progress(rows))
        self._save(*events)
        risk_book = portfolio.reserve_view(
            account, self._state.get("book", {}), self._proofs, self._now()
        )
        wait = any(leg.get("pending") for leg in risk_book.values())
        # 每次只提交一个新币意图。其余合格信号保存在本进程，下一次先核对实仓及保护。
        # 有界复核配额优先分给无重入负担的币，避免待复核的旧币挤占新币机会。
        candidates = sorted(
            scan.waiting + qualified, key=lambda r: (r["instId"] in exits, market.rank(r))
        )
        scan.waiting = []
        refresh = False
        attempts = 0
        attempt_limit = max(2, self._strategy.risk_slots) if self._strategy else 2
        for row in candidates:
            symbol = row["instId"]
            if not active():
                reason = "已暂停或收尾，不再入场。"
            elif self._review:
                reason = "原回执或余仓出现异常，仅管理已有仓位。请复核后重新确认。"
            elif self.timeline_ms() >= row["targetStart"] + three.BAR:
                reason = "入场时间窗已过，未提交。"
            elif symbol in self._state.get("book", {}):
                reason = "本币已有仓位或在途委托，不加仓。"
            elif (
                len(self._state.get("book", {})) >= self._capacity and not releasing
            ) or scan.entered >= self._capacity:
                reason = portfolio.SEATS_FULL
            elif wait:
                if len(scan.waiting) < self._capacity:
                    scan.waiting.append(row)
                    row["reason"] = (
                        "前一候选未发送，等待新快照复核。"
                        if refresh
                        else "等待原币平仓核清及预算复核，信号过期即作废。"
                        if releasing
                        else "等待前笔终态和组合复核。"
                    )
                    continue
                reason = (
                    "等待新快照复核，超出本批候选名额。"
                    if refresh
                    else "已有在途委托，超出本批候选名额。"
                )
            elif attempts >= attempt_limit:
                reason = "本批复核额度已用尽，未提交。"
            else:
                attempts += 1
                before = scan.entered
                reason = self._three_entry(account, row, scan, risk_book)
                # 预检拒绝不占席。丢弃刚用过的快照，后续候选留到下一次完整对账。
                refresh = "entryCheck" in row
                wait = wait or scan.entered != before or refresh
                if refresh:
                    scan.rest_reason = reason
                row.update(self._binding.api.sizing)
                if scan.entered == before:
                    if reason in (review.WAIT_SEAT, review.WAIT_SYMBOL, review.WAIT_FRESH):
                        scan.rest_reason = reason
                    else:
                        scan.refused += 1
                    if reason in review.COST_SKIPS:
                        scan.cost_skips += 1
                        scan.rest_reason = reason
            row["reason"] = reason
            self._save(
                {
                    "kind": "risk",
                    "reason": reason,
                    **({"costSkipped": True} if reason in review.COST_SKIPS else {}),
                    **{
                        k: row[k]
                        for k in (
                            "entryCheck",
                            "targetQty",
                            "plannedQty",
                            "sizeReason",
                            "sizeCaps",
                            *review.COST_FIELDS,
                            *review.REENTRY_FIELDS,
                        )
                        if k in row
                    },
                    "instId": symbol,
                    "decisionId": row["decisionId"],
                    "scanAt": scan.at,
                }
            )
        if not scan.done and (not scan.queue or self.timeline_ms() - scan.at >= market.WINDOW_MS):
            scan.done = self.timeline_ms()
            if scan.queue:
                self._save(*scan.groups("pending", scan.queue))
        if candidates or scan.done:
            self._save(scan.event("progress"))
        scan.points = sorted(scan.points + rows, key=market.rank)[: max(3, self._capacity)]
        self._view.update(
            **scan.panel([*rows, *candidates]), threePoints=[market.point(r) for r in scan.points]
        )
        if not self._view["pending"] and not self._view["hasPosition"] and not scan.entered:
            self._view["experimentStatus"] = (
                "本轮没有通过合约与报价筛选的品种。"
                if not scan.prices
                else "正在分批扫描，暂未建立初始仓位。"
                if not scan.done
                else scan.rest_reason or review.SKIP
                if scan.refused and scan.cost_skips == scan.refused
                else "部分信号未覆盖交易成本，其他候选未通过复核，维持空仓。"
                if scan.cost_skips
                else "本轮风控复核未通过，维持空仓。"
                if scan.refused
                else scan.rest_reason or "本轮没有可提交的信号，维持空仓。"
            )

    def _interrupt_scan(self):
        if self._scan and self._scan.waiting:
            self._save(
                *(
                    {
                        "kind": "risk",
                        "decisionId": row["decisionId"],
                        "instId": row["instId"],
                        "scanAt": self._scan.at,
                        "reason": "本轮已中断或结束，不再提交。",
                    }
                    for row in self._scan.waiting
                )
            )
            for row in self._scan.waiting:
                row["reason"] = "本轮已中断或结束，不再提交。"
            stopped = self._scan.waiting
            self._scan.waiting = []
            self._view.update(
                **self._scan.panel(stopped),
                threePoints=[market.point(r) for r in self._scan.points],
            )
        if self._scan and not self._scan.done and self._scan.queue:
            self._save(*self._scan.groups("pending", self._scan.queue))
            self._scan = None

    def _three_entry(self, account, entry, scan, risk_book):
        t = entry["targetStart"]
        self._binding.api.sizing = {}
        try:
            order, quote = self._binding.api.short_horizon_order(account, entry, risk_book)
        except INVALID_DATA as exc:
            if isinstance(exc, DemoError):
                exc.market_symbol = entry["instId"]
            if isinstance(exc, DemoError) and exc.kind in fault.TRANSIENT and not exc.unknown:
                self._fault(exc, "market")
                return "盘口或合约读取暂不可用，本轮跳过。"
            if isinstance(exc, DemoError) and exc.kind not in (
                "validation",
                "protocol",
                "rejected",
            ):
                raise
            if (
                isinstance(exc, DemoError)
                and getattr(exc, "price_drift", False)
                and not exc.unknown
            ):
                entry["priceDrift"] = True
            if isinstance(exc, DemoError) and str(exc) in market.SAFE_REASONS | {
                portfolio.NO_CAPACITY,
                portfolio.UNVERIFIED,
            }:
                return str(exc)
            sizing = self._binding.api.sizing
            if sizing.get("plannedQty") == "0" and sizing.get("sizeReason"):
                return "可执行张数未达最小值，详见盘口与预算上限。"
            self._fault(exc, "risk")
            return "合约、杠杆、保护或风险预算复核失败。"
        note = "已登记优先意图，请核对委托回执。"
        mode = self._state.get("reviewSha256")
        if mode in (*exploration.COST_POLICIES, fifteen.DYNAMIC, fifteen.STRICT):
            metrics = self._binding.api.sizing
            expected = number(entry["expectedReturnBps"], signed=True)
            entry.update(
                review.entry_cost(
                    expected,
                    *(
                        number(metrics[k])
                        for k in ("entryFeeBps", "entrySpreadBps", "entrySlipBps")
                    ),
                )
            )
            covered = Decimal(entry["edgeAfterCostBps"]) > 0
            if mode in (exploration.DYNAMIC_REVIEW, fifteen.DYNAMIC):
                refusal = None
                if settled := self._state.get("settledExits", {}).get(entry["instId"]):
                    result = review.reentry(
                        settled,
                        entry,
                        scan.recent.get(entry["instId"]),
                        prefrozen=mode == fifteen.DYNAMIC,
                    )
                    if result == review.WAIT_FRESH:
                        refusal = result
                    elif not covered:
                        refusal = review.WAIT_NET
                    elif result in (review.REENTER, review.NO_BASE, review.CONFIRMED):
                        note = result
                    else:
                        refusal = result or review.WAIT_GAIN
            elif mode == exploration.TRIAL_REVIEW:
                refusal = review.trial_gate(
                    self._state, self._capacity, entry["instId"], t, covered
                )
            else:
                refusal = None if covered else review.SKIP
            if refusal:
                self._binding.api.discard_entry()
                return refusal
            if not covered:
                note = review.TRIAL
        previous = self._view.get("fault")
        if (
            previous
            and not previous.get("faultRecovered")
            and previous.get("instId") == entry["instId"]
            and previous["faultStage"] in ("market", "risk")
            and previous["faultEndpoint"]
            in ("BOOK", "MARK", "LEVERAGE", "TIERS", "FEES", "PUBLIC", "PRODUCTS")
        ):
            recovered = dict(previous, faultRecovered=self.timeline_ms())
            self._view["fault"] = recovered
            self._save({"kind": "error", "reason": "原合约盘口与风险复核已通过。", **recovered})
        if (
            not self._active.is_set()
            or self._closing.is_set()
            or max(self.timeline_ms(), self._now()) >= t + three.BAR
        ):
            return "已暂停或信号过期，不提交。"
        pending = intent(
            order, entry["decisionId"], order.signal.terms.mark, self._journal.session_id
        )
        pending.update(exitAt=entry.get("reviewAt", entry["targetEnd"]), entryUntil=t + three.BAR)
        skipped = self._submit(
            pending,
            **self._binding.api.sizing,
            quote_ms=quote,
            exitBlocked=False,
            cooldown=self.timeline_ms() + (fifteen.STEP if self._fifteen else three.STEP),
            leverage=order.leverage,
            face=amount(order.signal.instrument.contract_value),
            reserve=pending["reserve"],
            direction=entry["side"],
            quantity=pending["body"]["sz"],
            filled="0",
            report="intent",
        )
        if skipped:
            entry["entryCheck"] = skipped
            return self._view["experimentStatus"]
        scan.entered += 1
        entry["priority"] = True
        return note

    def request_finish(self):
        self._closing.set()
        if self._fifteen:
            self._fifteen.close()
        binding = self._binding
        if binding and binding.experiment:
            binding.api.finish()
        else:
            self.request_pause()

    def _assess(self, account):
        at = self.timeline_ms()

        def active():
            return self._active.is_set() and not self._closing.is_set()

        if at < self._assess_at or not active() or self._view["state"] != "running":
            return
        self._stage = "market"
        point, shadow = assessment.evaluate(
            self._binding.api,
            self._journal,
            self._home or data_home(),
            account,
            at,
            pending=self._state["pending"],
            holding=self._state["holding"],
            plan=self._plan,
            research_model=self._research_model,
            active=active,
            on_fault=self._fault,
        )
        if not active():
            return
        self._assess_at = point["nextAt"]
        # 每轮只记一次评估，复用同一输入时引用原预测键和实际生成时间。
        events = [{"kind": "risk", "evaluation": True, "instId": xp.SYMBOL, **point}]
        if shadow:
            events.insert(0, shadow)
        self._save(*events)
        self._view["assessment"] = point
        if point["status"] in ("shadow", "data_gap", "no_funds") and not self._plan:
            self._view["experimentStatus"] = point["reason"]

    def _experiment_step(self, account):
        self._stage = "model"
        at = self.timeline_ms()
        if self._closing.is_set() or not self._active.is_set():
            return
        plan = self._plan
        if plan:
            t = plan["target"]
            if min(at, self._now()) < t:
                return
            self._plan = None
            self._view["nextTargetAt"] = xp.target(at)
            if max(at, self._now()) >= t + xp.ENTRY_MS or not account.flat():
                self._skip("入场时段已过或专户非空，本次不提交。", plan["decisionId"])
                return
            try:
                xp.check_model(self._home or data_home())
                order, quote = self._binding.api.experiment_order(account.balance, plan["side"], t)
            except DemoError as exc:
                if exc.kind not in ("validation", "protocol"):
                    raise
                self._fault(exc, "risk")
                self._skip("合约、费率、杠杆或报价未核实，本次不提交。", plan["decisionId"])
                return
            except INVALID_DATA as exc:
                self._fault(exc, "model")
                self._skip("模型或风控复核未通过，本次不提交。", plan["decisionId"])
                return
            if self._closing.is_set() or not self._active.is_set():
                self._skip("已暂停或收尾，本次不提交。", plan["decisionId"])
                return
            pending = intent(
                order, plan["decisionId"], order.signal.terms.mark, self._journal.session_id
            )
            pending["exitAt"] = t + DAY
            self._view["experimentStatus"] = "已产生模拟意图，等待交易所回执。"
            self._submit(pending, quote_ms=quote, lastSignal=t, exitBlocked=False)
            return
        t = xp.target(at)
        self._view["nextTargetAt"] = t
        if self._attempt == t or at < t - HOUR:
            if (
                not self._binding.fixture
                and at >= self._labels_after
                and at < self._assess_at
                and at < t - HOUR
                and at % DAY >= xp.ENTRY_MS
            ):
                self._labels_after = at + 300_000
                mature_labels(self._conn)
            return
        if at < self._retry_at or min(at, self._now()) < t - HOUR or max(at, self._now()) >= t:
            return
        key = xp.forecast_key(t)
        # Journal 独占数据库锁。跨会话、跨重启不再给同一契约、品种、目标日发第二报。
        self._journal.check()
        if self._journal.forecast_exists(key):
            self._attempt = t
            self._skip("已有目标日记录，禁止重复预测或重新提交。")
            return
        self._retry_at = at + 60_000
        try:
            rows, received = self._binding.api.experiment_hours(t)
            signal, extra = xp.predict(self._home or data_home(), rows, received, clock=self._now)
        except DemoError:
            raise
        except INVALID_DATA as exc:
            self._fault(exc, "model")
            self._skip("预测输入未齐、时钟异常或模型不可用，暂不发报。")
            return
        if (
            signal.at_ms != t
            or extra["forecastKeySha256"] != key
            or not received <= extra["generatedAt"] <= self.timeline_ms() < t
            or self._now() >= t
            or not self._active.is_set()
            or self._closing.is_set()
        ):
            self._skip("已暂停或预测迟到，本次不提交。")
            return
        side = (
            "buy"
            if signal.probability_up > 0.5
            else "sell"
            if signal.probability_up < 0.5
            else "hold"
        )
        decision_id = uuid4().hex
        event = {
            "kind": "decision",
            "decisionId": decision_id,
            "model": MODEL,
            "modelDigest": PIN,
            **signal.evidence(
                extra["generatedAt"], historical=False, fixture=self._binding.fixture
            ),
            **extra,
            "side": side,
            "ruleVersion": "1.0",
            "result": "hold" if side == "hold" else "intent",
            "reason": "上涨概率等于一半，本次观望。"
            if side == "hold"
            else "已记录前瞻预测，零点后须通过行情及风险复核。",
        }
        self._attempt = t
        self._save(event)
        # 只有零点前已经同步提交的本次会话记录可触发下一阶段，不从检查点重建意图。
        if (
            max(self.timeline_ms(), self._now()) >= t
            or self._view["decisions"][0]["predictionKind"] != "prospective"
            or not self._active.is_set()
            or self._closing.is_set()
        ):
            self._skip("未在目标期前完成签收，本次不提交。")
        elif side == "hold":
            self._view["experimentStatus"] = event["reason"]
        else:
            self._view["experimentStatus"] = event["reason"]
            self._plan = {"decisionId": decision_id, "side": side, "target": t}

    def _skip(self, reason, decision_id=None):
        self._view["experimentStatus"] = reason
        self._save({"kind": "risk", "reason": reason, "decisionId": decision_id})

    def finish(self, *, immediate=False) -> dict:
        """停止新增。仅本人确认的三分钟收尾可立即只减仓，不能撤单或跳过对账。"""
        self.request_finish()
        with self._lock:
            if not self._binding or (
                self._binding.executor is not None and not self._binding.experiment
            ):
                raise Rejected("收尾须在已核实的只读会话执行")
            if self._plan:
                self._skip("收尾前的信号已作废，本次不再入场。", self._plan["decisionId"])
            self._plan = None
            self._interrupt_scan()
            self._fast_finish = bool(
                immediate is True
                and self._view.get("threeMinute")
                and self._binding.experiment
                and self._active.is_set()
            )
            self._retry_exits = (
                {
                    sym
                    for sym, item in self._state.get("book", {}).items()
                    if item.get("exitBlocked") and item.get("holding") and not item.get("pending")
                }
                if self._fast_finish
                else set()
            )
            # 旧版在结案后可能带有上场的起点和币数。同场断线恢复才沿用本场起点。
            now = self.timeline_ms()
            start = self._state.get("finishStartedAt")
            if (
                not self._state.get("finishing")
                or type(start) is not int
                or not (self._view.get("startedAt") or 1) <= start <= now
            ):
                self._state["finishStartedAt"] = now
                self._state["finishCount"] = len(self._state.get("book", {}))
            self._state["finishing"] = True
            if self._recovery and not self._state.get("book"):
                self.request_pause()
                self._recovery = None
                self._rechecks = 0
            # 旧版通用阻断没有可恢复的委托权限。仅在本人结束时触发只读复核。
            if (
                not self._view["verified"]
                and not self._view.get("fault")
                and not self._outstanding()
            ):
                self._rechecks = 0
            if self._binding.experiment:
                self._view["experimentStatus"] = "收尾中，只核实原单和已有模拟仓位的退出条件。"
            self._status(
                "finishing",
                "确认立即收尾，按币核实原仓并只减仓，未决币隔离。"
                if self._fast_finish
                else "收尾中，停止新增，仅核对原单和已确认的模拟退出条件。"
                if self._binding.experiment
                else "收尾中，持续核对委托、持仓及保护，不新增或代为平仓。",
            )
            return self.tick()

    def _open(self, *, model: str | None, expected: str | None = None) -> dict:
        with self._lock:
            check_environment()
            if self._active.is_set():
                raise Rejected("模拟会话已启动")
            self._release()
            self._view = _empty()
            self._bill_fault = None
            self._bill_retry = self._bill_failures = 0
            self._rechecks = None
            self._stage = "connect"
            self._review = False
            self._receipt_faults.clear()
            self._fast_finish = False
            self._proofs.clear()
            self._strategy = None
            self._fifteen = None
            self._closing.clear()
            self._attempt = self._retry_at = 0
            self._active.set()
            try:
                binding = self._binding = _bind(self._stack, self._keys, self._home or data_home())
                if (expected and expected != binding.account) or (
                    model is None and binding.executor is not None
                ):
                    raise DemoError("account", "请先核对原模拟专户和未决记录")
                # 适配器决定传输来源。模拟服务联测从第一条事件起就必须标成夹具。
                proof = binding.api.verify()
                if proof.get("source") == "fixture" and not binding.fixture:
                    binding = self._binding = replace(binding, fixture=True)
                binding.validate(proof)
                if not binding.fixture:
                    from .demo_writer import reserve

                    self._stack.enter_context(reserve(binding.account))
                self._journal = Journal(self._conn, binding.account, fixture=binding.fixture)
                previous = self._journal.acquire()
                self._stack.callback(self._journal.release)
                if self._deferred_fault and self._journal.previous_id == self._deferred_fault[0]:
                    self._journal.record_incident(self._deferred_fault[1])
                    self._deferred_fault = None
                self._state = (
                    previous
                    if previous is not None
                    else {
                        "pending": None,
                        "holding": None,
                        "lastSignal": 0,
                        "exitBlocked": False,
                    }
                )
                self._original_legs = {
                    leg["holding"]["clOrdId"]
                    for leg in self._state.get("book", {}).values()
                    if leg.get("holding")
                }
                # 重启时仍在途的开仓也属于原场次，核实迟到成交后仍要核对保护归属。
                for leg in self._state.get("book", {}).values():
                    pending = leg.get("pending")
                    if pending and pending["body"]["reduceOnly"] is False:
                        self._original_legs.add(pending["body"]["clOrdId"])
                restored = {}
                if previous and previous.get("fifteen") and not self._journal.previous_ended():
                    if (
                        model is not None
                        or previous.get("strategyRecord")
                        or previous.get("featureSha256")
                        or (
                            not previous.get("intentRecord")
                            and set(previous.get("book", {})) - {"BTC-USDT-SWAP"}
                        )
                        or len(previous.get("book", {}))
                        > previous.get("intentRecord", {}).get("limit", 1)
                    ):
                        raise Rejected(portfolio.UNVERIFIED)
                    restored = self._journal.resume_flat(
                        (fifteen.CONTRACT if previous.get("intentRecord") else fifteen.LEGACY,),
                        fifteen.MODEL,
                        self.timeline_ms(),
                        portfolio=True,
                        pair_record=previous.get("intentRecord"),
                    )
                    if not restored or restored.pop("fifteenDigest", None) != previous["fifteen"]:
                        raise Rejected(portfolio.UNVERIFIED)
                    record = previous.get("intentRecord")
                    if record:
                        if (
                            restored.pop("intentRecordDigest", None) != sha(encode(record))
                            or record["startedAt"] != restored["startedAt"]
                        ):
                            raise Rejected(portfolio.UNVERIFIED)
                        policy = fifteen.restore_policy(record, previous["fifteen"])
                        restored["intentPolicy"] = {**policy.entry(), "limit": record["limit"]}
                        if record.get("pair"):
                            from .demo_pair import identity

                            restored.update(
                                identity(record),
                                pairWarmKnown=False,
                                pairMature=0,
                                pairHistory=0,
                                pairRequired=96,
                            )
                    settings = (record or {}).get("options", {})
                    if any(
                        type(previous.get(key, default)) is not type(settings.get(key, default))
                        or previous.get(key, default) != settings.get(key, default)
                        for key, default in (
                            ("reviewSha256", None),
                            ("notionalPercent", 0),
                            ("sizingSha256", None),
                            ("fullBudget", False),
                        )
                    ):
                        raise Rejected("原场次复评或预算与策略快照不符")
                    restored.update(
                        experiment=False,
                        threeMinute=True,
                        horizonSeconds=900,
                        fifteenDigest=previous["fifteen"],
                        fifteenFirst=previous.get("fifteenFirst"),
                        fifteenUntil=previous.get("fifteenUntil"),
                    )
                    # 配对有仓重启仅允许再次明确确认收尾，不得锁死只减仓入口。
                    if previous.get("finishing") and not (
                        restored.get("pairManifest") and previous.get("book")
                    ):
                        self._closing.set()
                elif previous and previous.get("book"):
                    if model is not None or previous.get("bookContract") != exploration.CONTRACT:
                        raise Rejected(portfolio.UNVERIFIED)
                    restored = self._journal.resume_flat(
                        (exploration.CONTRACT, *exploration.CATALOGS),
                        three.MODEL,
                        self.timeline_ms(),
                        portfolio=True,
                    )
                    if not restored:
                        raise Rejected(portfolio.UNVERIFIED)
                    restored.update(experiment=False, threeMinute=True)
                elif previous and previous.get("finishing"):
                    if model is not None:
                        raise Rejected("原场次正在收尾，只可验证连接。")
                    restored = self._journal.resume_closing(self.timeline_ms())
                    if previous.get("strategyRecord"):
                        restored = self._journal.resume_flat(
                            exploration.CATALOGS, three.MODEL, self.timeline_ms(), portfolio=True
                        )
                        if not restored:
                            raise Rejected("原组合收尾记录未核实")
                        restored.update(experiment=False, threeMinute=True)
                    self._closing.set()
                    if not self._outstanding() and not any(
                        previous.get(k) for k in ("openOrders", "hasPosition")
                    ):
                        self._rechecks = 0
                elif (
                    model is None
                    and previous
                    and not any(
                        previous.get(k)
                        for k in (
                            "pending",
                            "holding",
                            "openOrders",
                            "hasPosition",
                            "finishing",
                            "exitBlocked",
                        )
                    )
                ):
                    restored = self._journal.resume_flat(xp.CONTRACT, MODEL, self.timeline_ms())
                    if restored:
                        restored["nextTargetAt"] = xp.target(self.timeline_ms())
                    else:
                        restored = self._journal.resume_flat(
                            (exploration.CONTRACT, *exploration.CATALOGS),
                            three.MODEL,
                            self.timeline_ms(),
                        )
                        if restored:
                            restored.update(experiment=False, threeMinute=True)
                        elif self._journal.previous_ended():
                            # 先留存跨场证据，直至新连接实际读到专户空仓。中途断线也不能按时间推断。
                            self._state["retiredSession"] = self._journal.previous_id
                if restored.get("threeMinute"):
                    from .strategies.contract import FrozenStrategy
                    from .strategies.portfolio import checked_entry

                    contract = restored.pop("runContract")
                    if restored.get("featureSha256") not in (None, three.PUBLIC) or restored.get(
                        "featureSha256"
                    ) != self._state.get("featureSha256"):
                        raise Rejected("原行情来源未核实")
                    self._journal.feature = restored.get("featureSha256")
                    reviews = (
                        fifteen.REVIEWS
                        if restored.get("horizonSeconds") == 900
                        else exploration.REVIEWS
                    )
                    if restored.get("reviewSha256") not in (
                        None,
                        *reviews,
                    ) or restored.get("reviewSha256") != self._state.get("reviewSha256"):
                        raise Rejected("原续持授权无法核对")
                    saved = restored.get("notionalPercent", 0)
                    if (
                        type(saved) is not int
                        or saved not in TARGETS
                        or saved != self._state.get("notionalPercent", 0)
                        or restored.get("sizingSha256") != self._state.get("sizingSha256")
                        or type(restored.get("fullBudget", False)) is not bool
                        or restored.get("fullBudget", False)
                        is not self._state.get("fullBudget", False)
                        or (restored.get("fullBudget") and saved != 0)
                        or restored.get("sizingSha256")
                        != exploration.sizing_fields(exploration.target_of(restored)).get(
                            "sizingSha256"
                        )
                    ):
                        raise Rejected("原场次资金预算无法核实")
                    digest = restored.pop("runStrategy")
                    limit = restored.pop("runLimit")
                    record = self._state.get("strategyRecord")
                    if contract in exploration.CATALOGS:
                        if not record or record["startedAt"] != restored["startedAt"]:
                            raise Rejected("原策略记录缺失")
                        frozen = FrozenStrategy(checked_entry(record["entry"]), limit)
                        if (
                            exploration.execution(frozen) != contract
                            or len(self._state.get("book", {})) > frozen.positions
                        ):
                            raise Rejected("原组合授权不一致")
                        if frozen.identity != record["strategy"] or frozen.rule.digest != digest:
                            raise Rejected("原策略记录不一致")
                        self._strategy = frozen
                        restored["strategy"] = frozen.view
                    elif record or digest:
                        raise Rejected("原策略契约冲突")
                else:
                    for key in ("fifteen", "fifteenLast", "fifteenDue", "intentRecord", "flowPair"):
                        self._state.pop(key, None)
                    self._state.pop("strategyRecord", None)
                    self._state.pop("fullBudget", None)
                    self._state.pop("notionalPercent", None)
                    self._state.pop("sizingSha256", None)
                    self._state.pop("featureSha256", None)
                    self._state.pop("reviewSha256", None)
                self._view = {
                    **self._view,
                    "model": None if binding.executor else model,
                    **restored,
                    "configured": True,
                    "sessionId": self._journal.session_id,
                }
                self._status("recovering", "正在核对模拟专户与上次会话的未决委托")
                # 常规连接只读。虚拟实验只能在连接后由显式确认的独立命令启动。
                if self._active.is_set() and binding.executor:
                    proof = binding.executor.start()
                    binding.validate(proof)
                if not self._active.is_set():
                    return self.pause()
                self._fixture_offset = (
                    0 if type(self._binding.api) is DemoAPI else proof["at_ms"] - now_ms()
                )
                self._view = {
                    **self._view,
                    "source": binding.source,
                    "verified": self._rechecks is None,
                    "verifiedAt": proof["at_ms"],
                }
                if model is None:
                    self.request_pause()
                    self._status(
                        "paused",
                        "已恢复上次实验记录，须重新确认后继续。"
                        if restored
                        else "专户监测中，尚未启动模型。",
                    )
                return self.tick()
            except DemoError:
                self._release()
                raise
            except Exception as exc:  # noqa: BLE001  只输出分类，启动失败须释放资源。
                row = getattr(exc, "session_fault", None) or fault.details(
                    exc, self._stage, self.timeline_ms()
                )
                self._view = {
                    **self._view,
                    "state": "blocked",
                    "reason": fault.message(row),
                    "fault": row,
                }
                self._release()
                error = Rejected("无法启动，请核实独占会话、模拟专户及本机配置")
                error.session_fault = row
                raise error from None

    def _track(self, current, stamp):
        """只比较启动后同一会话的真实权益，资金构成另取模拟交易账单。"""
        view = self._view
        point = {"at": stamp, "equity": current["equity"]}
        series = view["series"]
        if series and stamp < series[-1]["at"]:
            raise Rejected("账户采集时钟倒退")
        if series and stamp == series[-1]["at"]:
            series.pop()
        view["series"] = [*series[-239:], point]
        if not view["startedAt"]:
            return
        if "baseline" not in view:
            view["baseline"] = {**point, "serverAt": self._now()}
            return
        baseline = view["baseline"]
        if stamp <= baseline["at"]:
            return
        with localcontext() as ctx:
            ctx.prec = 70
            initial = Decimal(baseline["equity"])
            delta = Decimal(point["equity"]) - initial
            view["change"] = {
                "amount": amount(delta),
                "percent": format(delta * 100 / initial, ".6f"),
                "since": baseline["at"],
            }
        if baseline.get("serverAt") is None or not callable(
            getattr(self._binding.api, "session_bills", None)
        ):
            return
        if stamp < self._bill_retry:
            return
        if self._fast_finish and self._state.get("book"):
            # 未核清原仓前把网络时隙留给原单和保护，费用不沿用旧值；清账后再查询。
            view["bills"] = None
            return
        self._stage = "bills"
        try:
            bills = self._binding.api.session_bills(baseline["serverAt"], self._now())
            if bills["source"] != self._binding.source:
                error = DemoError("environment", "账单来源不匹配")
                error.diagnostic = "bill_source"
                raise error
        except DemoError as exc:
            view["bills"] = None
            if (
                exc.kind
                in (
                    "environment",
                    "permission",
                    "authentication",
                    "account",
                    "ip",
                    "clock",
                    "redirect",
                    "paused",
                )
                or exc.unknown
            ):
                raise
            # 只读附属数据故障独立退避，不能重置执行阻断或吞掉未决回执。
            row = fault.details(exc, "bills", stamp, self._bill_fault)
            self._bill_fault = row
            self._bill_failures = min(5, self._bill_failures + 1)
            self._bill_retry = (
                stamp + (10_000, 20_000, 40_000, 80_000, 120_000)[self._bill_failures - 1]
            )
            row["faultRetryAt"] = self._bill_retry
            if (
                view["verified"]
                and self._rechecks is None
                and view["state"] != "blocked"
                and (
                    not view.get("fault")
                    or view["fault"]["faultStage"] == "bills"
                    or view["fault"].get("faultRecovered")
                )
            ):
                view["fault"] = row
            self._save({"kind": "error", "reason": fault.message(row), **row})
            return
        view["bills"] = bills
        if self._bill_fault:
            row = dict(self._bill_fault, faultRecovered=self.timeline_ms())
            row.pop("faultRetryAt", None)
            if view.get("fault") == self._bill_fault:
                view["fault"] = row
            self._bill_fault = None
            self._bill_retry = self._bill_failures = 0
            self._save({"kind": "error", "reason": "会话账单已恢复完整核对。", **row})

    def _account(self, account: Account):
        self._stage = "account"
        current = account.view()
        if (
            self._state.get("retiredSession")
            and self._state["retiredSession"] != self._journal.session_id
            and not self._view.get("startedAt")
            and self._view["verified"]
            and self._flat_before()
            and not self._outstanding()
            and account.flat()
        ):
            # 只清上场的换手约束。保留旧账、日频信号水位和所有安全状态。
            for name in (
                "settledExits",
                "closedSeats",
                "restUntil",
                "cooldowns",
                "threeCooldown",
                "finishStartedAt",
                "finishCount",
                "retiredSession",
            ):
                self._state.pop(name, None)
        if self._view.get("threeMinute"):
            summary = portfolio.summary(
                account,
                self._state.get("book", {}),
                self._now(),
                limit=self._capacity,
                cash=self._state.get("fullBudget") is True,
                proofs=self._proofs,
            )
            self._view["portfolio"] = summary
            current["portfolio"] = summary
            protection = (
                {"verified": all(item["covered"] for item in summary["items"]), "at": self._now()}
                if summary["items"]
                else None
            )
        elif self._state["holding"]:
            covered = account.covered(self._state["holding"], self._now())
            protection = {"verified": covered, "at": self._now()}
        else:
            protection = None
        self._view = {**self._view, "protection": protection}
        if not self._binding.executor or self._binding.experiment:
            # 本轮可能先完成保护、成交或收尾查询。不能用这些工作的结束时间刷新旧样本。
            sampled = account.read_at_ms if account.read_at_ms is not None else self.timeline_ms()
            self._track(current, sampled)
            bills = self._view.get("bills") or {}
            change = self._view.get("change") or {}
            current.update(
                sampledAt=sampled,
                baselineServerAt=(self._view.get("baseline") or {}).get("serverAt"),
                startedAt=self._view.get("startedAt"),
                changeAmount=change.get("amount"),
                changePercent=change.get("percent"),
                netTransfers=bills.get("transfers"),
                tradingFees=bills.get("tradingFees"),
                fundingTotal=bills.get("funding"),
                billsThrough=bills.get("through"),
            )
        if self._view.get("threeMinute") and self._view.get("startedAt"):
            if self._results is None or self._results.sid != self._journal.session_id:
                self._results = results.Results.replay(
                    self._journal.conn, self._journal.session_id, self._binding.source
                )
            proof = (
                getattr(self._binding.api, "_bill_match", None)
                if current.get("billsThrough")
                else None
            )
            self._results.reconcile(current, proof, self._state.get("book", {}))
        self._save({"kind": "account", "source": self._binding.source, **current})
        # 余额清单只随当前本机会话展示，不加入反馈、检查点或策略预算。
        if account.assets is not None:
            displayed = deepcopy(self._view["account"])
            displayed["assetOverview"] = account.assets
            for item in displayed["positions"]:
                symbol = item["instId"]
                leg = self._state.get("book", {}).get(symbol, {})
                held = (
                    leg.get("holding")
                    if self._view.get("threeMinute")
                    else self._state.get("holding")
                )
                pos = account.positions[symbol]
                item.update(origin="unclaimed", notionalUsd=amount(pos.notional_usd))
                if (
                    isinstance(held, dict)
                    and held.get("instId") == symbol
                    and pos.net == number(held["net"], signed=True)
                    and held.get("average")
                    and pos.average == number(held["average"], positive=True)
                ):
                    item["origin"] = (
                        "restored" if held.get("clOrdId") in self._original_legs else "session"
                    )
            self._view["account"] = displayed
        self._stage = "protect"

    def _check(self):
        check_environment()
        self._journal.check()
        if not self._active.is_set() or self._binding.executor is None:
            raise Rejected("当前会话未取得执行权限")

    @staticmethod
    def _restore_increase(pending):
        prior = pending.get("increase")
        if not prior:
            return {}
        return dict(
            reserve=prior["priorReserve"], adds=prior["adds"], lastIncrease=prior["lastIncrease"]
        )

    def _entry_refusal(self, leg, pending, code):
        if type(self._binding.executor) is DemoAPI:
            self._binding.executor.discard_entry()
        reason = entry_checks.CHECKS[code] + "，本币未发送。"
        self._save(
            dict(order_event(pending, "rejected"), reason=reason, entryCheck=code),
            leg=leg,
            pending=None,
            report="rejected",
            **self._restore_increase(pending),
        )
        self._view["experimentStatus"] = reason
        return code

    def _entry_failure(self, leg, pending, error):
        """仅在执行器证明本次开仓从未交给传输层后调用。不得重用原意图。"""
        api = self._binding.executor
        transient = (
            isinstance(error, DemoError)
            and not error.unknown
            and error.kind in fault.TRANSIENT
            and getattr(error, "demo_trace", ("",))[0] in ("PUBLIC", "PRODUCTS", "LEVERAGE")
        )
        if isinstance(error, EntryCheck):
            check = error.diagnostic
        elif transient:
            check = "entry_market_read"
        elif self._retryable_read(error):
            check = "entry_account_read"
        elif isinstance(error, DemoError) and error.kind == "paused":
            check = "entry_paused"
        else:
            check = "entry_unverified"
        self._entry_refusal(leg, pending, check)
        if isinstance(error, DemoError):
            error.unsent_symbol = leg
        # 绝不清除其他原因的暂停、未知写入、回执或组合复核。
        if (
            (check in entry_checks.SKIP or transient)
            and self._active.is_set()
            and not self._closing.is_set()
            and not self._review
            and not self._recovery
            and api._running
            and api._verified
            and not api._write_hold
            and not api._unknown
            and not api._unresolved_ids
        ):
            if transient:
                self._fault(error, "market")
            return check
        if check == "entry_paused" and (not self._active.is_set() or self._closing.is_set()):
            return check
        # 私有账户读故障由两轮重新核验处理；结构冲突和权限问题保持硬阻断。
        self._stage = "account"
        raise error

    def _submit(self, pending, *events, quote_ms=None, **changes):
        self._check()
        leg = pending["body"]["instId"] if self._view.get("threeMinute") else None
        prior = self._state.get("book", {}).get(leg)
        self._save(*events, order_event(pending, "intent"), leg=leg, pending=pending, **changes)
        # 独立提交后才允许写请求。即使进程在此退出，恢复也只能查原单。
        if not self._active.is_set() or (
            not leg and quote_ms is not None and not 0 <= self._now() - quote_ms < QUOTE_MS
        ):
            if leg and not pending["body"]["reduceOnly"]:
                return self._entry_refusal(leg, pending, "entry_paused")
            self._save(
                dict(order_event(pending, "rejected"), reason="暂停或报价过期，未发送委托。"),
                leg=leg,
                pending=None,
                **({"report": "rejected"} if leg else {}),
            )
            if leg:
                self._view["experimentStatus"] = "已暂停或报价过期，本币未发送。"
            else:
                self._block("暂停或报价已过期，未发送本次委托")
            return
        self._check()
        try:
            # 时钟样本也可能在意图落盘后失效。此处和最终发送闸共用同一未发送证明。
            if leg and quote_ms is not None and not 0 <= self._now() - quote_ms < QUOTE_MS:
                raise EntryCheck("entry_expired")
            if self._binding.experiment and not pending["body"]["reduceOnly"]:
                deadline = min(
                    quote_ms + QUOTE_MS,
                    pending.get("entryUntil", pending["exitAt"] - DAY + xp.ENTRY_MS),
                )
                row = self._binding.executor.place(deepcopy(pending["body"]), deadline=deadline)
            else:
                row = self._binding.executor.place(deepcopy(pending["body"]))
            self._source(row)
            oid = accepted(row, pending["body"]["clOrdId"])
        except Exception as error:
            api = self._binding.executor
            # 仅限确定从未交给传输层的意图。退出预检失败也要还原原仓的已核实数量和保护。
            restore_leg = prior if leg and pending["body"]["reduceOnly"] else None
            if (
                leg
                and (
                    not pending["body"]["reduceOnly"]
                    or (restore_leg and not restore_leg.get("pending"))
                )
                and type(api) is DemoAPI
                and pending["body"]["clOrdId"] not in api._ids
                and pending["body"]["clOrdId"] not in api._submitted
                and api.submitted_at(pending["body"]["clOrdId"]) is None
                and not getattr(error, "unknown", False)
                and pending["body"]["clOrdId"] not in api._unresolved_ids
            ):
                if not pending["body"]["reduceOnly"]:
                    return self._entry_failure(leg, pending, error)
                self._save(
                    dict(
                        order_event(pending, "rejected"),
                        reason="提交前只读检查未完成，未发送，原意图作废。",
                    ),
                    leg=leg,
                    pending=None,
                    **(
                        {
                            k: restore_leg.get(k)
                            for k in ("quantity", "filled", "exitBlocked", "report")
                        }
                        if restore_leg
                        else {"report": "rejected"}
                    ),
                )
                self._stage = "account"
                raise
            sent = (
                api.submitted_at(pending["body"]["clOrdId"]) if isinstance(api, DemoAPI) else None
            )
            return self._submission_failure(leg, pending, error, sent)
        api = self._binding.executor
        sent = api.submitted_at(pending["body"]["clOrdId"]) if isinstance(api, DemoAPI) else None
        self._submission_ack(leg, pending, row, oid, sent)

    def _submission_failure(self, leg, pending, error, sent):
        keyed = bool(
            leg
            and getattr(error, "unknown", False)
            and error.kind in {"timeout", "network", "protocol"}
            and pending["body"]["clOrdId"] in self._binding.api._unresolved_ids
        )
        issue = self._fault(
            error, "submit", pending=getattr(error, "unknown", True), read_hold=keyed
        )
        pending = dict(pending, submittedAt=sent)
        if getattr(error, "unknown", None) is False and getattr(error, "kind", None) in (
            "rejected",
            "validation",
            "permission",
            "authentication",
            "environment",
            "account",
            "clock",
            "balance",
            "ip",
            "rate_limit",
            "paused",
        ):
            self._save(
                dict(order_event(pending, "rejected"), reason=fault.message(issue)),
                leg=leg,
                pending=None,
                **(
                    {
                        "report": "rejected",
                        **self._restore_increase(pending),
                        "rejectedExit": {**pending, "state": "rejected"}
                        if pending.get("threeExit")
                        and error.kind == "rejected"
                        and type(sent) is int
                        else None,
                    }
                    if leg
                    else {}
                ),
            )
            if leg and error.kind in ("validation", "rejected", "rate_limit", "paused"):
                self._view["experimentStatus"] = "本币委托被拒，保留记录，不重发。"
            else:
                self._block("模拟委托被拒，保留意图并暂停。不会再次提交该信号。")
        else:
            if leg:
                self._save(
                    order_event(pending, "unknown"),
                    leg=leg,
                    pending={**pending, "state": "unknown"},
                    issue=UNRESOLVED,
                )
                self._view["experimentStatus"] = UNRESOLVED
            else:
                self._save(order_event(pending, "unknown"))
                self._block(UNRESOLVED)

    def _submission_ack(self, leg, pending, row, oid, sent):
        updated = {**pending, "ordId": oid, "state": "accepted"}
        if sent is not None:
            updated["submittedAt"] = sent
        if row.get("ts"):
            updated["updatedAt"] = timestamp(row["ts"])
        self._save(order_event(updated, "accepted", remote=True), leg=leg, pending=updated)
        if self._binding.experiment:
            self._view["experimentStatus"] = "模拟委托已受理，等待核对实际成交和余仓。"

    def _source(self, row):
        if row.get("source", "fixture") != self._binding.source:
            raise Rejected("回执来源与会话不符")

    def _lookup(self, pending):
        api = self._binding.api
        order = restore(pending)
        try:
            detail = api.order(order.symbol, order.client_id)
        except INVALID_DATA as error:
            if getattr(error, "kind", None) != "not_found":
                raise
            # 51603 只表示本次查无记录。以原成交找回交易所号，再按双号核实完整回执。
            rows = api.fills(order.symbol, order.exchange_id or None)
            if not self._view.get("threeMinute"):
                self._fault(error, "receipt", pending=True)
                return None
            if not self._state.get("finishing"):
                raise
            fills = [
                r
                for r in rows
                if r.get("clOrdId") == order.client_id and r["instId"] == order.symbol
            ]
            if order.exchange_id and len(fills) != len(rows):
                raise Rejected("交易所原号对应的成交归属冲突") from None
            ids = {r["ordId"] for r in fills}
            if len(ids) > 1 or (order.exchange_id and ids - {order.exchange_id}):
                raise Rejected("同一原委托的成交编号冲突") from None
            oid = order.exchange_id or next(iter(ids), None)
            if not oid:
                if not (
                    type(api) is DemoAPI
                    and order.reduce_only
                    and pending["state"] == "unknown"
                    and self._now() - order.created_ms >= external.WAIT
                ):
                    raise
                detail = api.historical_order(order.symbol, order.client_id, order.created_ms)
                if detail is None:
                    raise
                fills = api.fills(order.symbol, detail["ordId"])
            else:
                detail = api.order(order.symbol, order.client_id, exchange_id=oid)
        else:
            fills = api.fills(order.symbol, detail["ordId"])
        self._source(detail)
        for trade in fills:
            self._source(trade)
        at = api.receipt_clock(detail, fills) if type(api) is DemoAPI else self._now()
        return receipt(order, detail, fills, at, number(pending["accFillSz"]))

    def _settle(self, pending, evidence, account):
        updated, holding, events = reconcile(
            pending, evidence, account, self._state["holding"], self._binding.source
        )
        if events:
            changes = {}
            if pending.get("threeExit") and updated is None and holding is None and account.flat():
                changes["exitBlocked"] = False
            self._save(*events, pending=updated, holding=holding, **changes)
        if updated is None:
            if type(self._binding.api) is DemoAPI:
                self._binding.api._terminal_verified(pending["body"]["clOrdId"], evidence.order_id)
            if self._binding.experiment:
                self._view["experimentStatus"] = (
                    "已核实模拟仓位，持续检查保护及退出条件。"
                    if holding
                    else "原委托已核对且无余仓，等待下一次合格信号。"
                )
            if pending["body"]["reduceOnly"] and holding:
                self._block("只减仓未全部成交，保留余仓和告警，须人工核查。")
            elif self._view["state"] == "blocked":
                self._status("paused", "原委托已核对，确认后方可重新启动。")
            return
        if (
            self._active.is_set()
            and self._binding.executor is not None
            and updated["sessionId"] == self._journal.session_id
            and not self._closing.is_set()
            and not updated["cancelRequested"]
            and not updated["body"]["reduceOnly"]
        ):
            # 只有本次会话自己发出、查询确认仍在途的首仓 IOC 才允许请求撤余。
            claimed = {**updated, "cancelRequested": True}
            self._save({"kind": "risk", "reason": "已核实在途余单，正在请求撤余"}, pending=claimed)
            self._check()
            body = updated["body"]
            row = self._binding.executor.cancel(body["instId"], body["clOrdId"])
            self._source(row)
            if accepted(row, body["clOrdId"]) != updated["ordId"]:
                raise Rejected("撤单回执与原单不符")
            self._save({"kind": "risk", "reason": "撤余请求已受理，等待委托终态"})

    def _protective_events(self, holding):
        detail, fills = self._binding.api.protective_fills(holding)
        self._source(detail)
        common = {
            "source": self._binding.source,
            "decisionId": holding["decisionId"],
            "instId": holding["instId"],
            "ordId": detail["ordId"],
            "side": detail["side"],
            "clOrdId": detail.get("clOrdId"),
        }
        events = [
            dict(
                **common,
                kind="order",
                ordType="market",
                reduceOnly=True,
                state="filled",
                sz=detail["sz"],
                accFillSz=detail["accFillSz"],
                updatedAt=timestamp(detail["uTime"]),
                reason="已从原保护单核实交易所只减仓委托及成交。",
            )
        ]
        for trade in fills:
            self._source(trade)
            events.append(
                dict(
                    **common,
                    kind="fill",
                    tradeId=trade["tradeId"],
                    fillTime=timestamp(trade["fillTime"]),
                    fillSz=trade["fillSz"],
                    fillPx=trade["fillPx"],
                    fee=trade["fee"],
                    feeCcy=trade["feeCcy"],
                    fillPnl=trade.get("fillPnl"),
                )
            )
        return events

    def _protective_exit(self, holding, *, leg=None):
        events = []
        for part in holding.get("parts", [{}]):
            events.extend(self._protective_events({**holding, **part}))
        if leg:
            previous = self._view.get("fault")
            if (
                previous
                and previous.get("instId") == leg
                and previous.get("faultStage") == "protect"
                and not previous.get("faultRecovered")
                and (
                    previous["faultKind"] in fault.TRANSIENT | {"not_found"}
                    or (previous.get("faultCheck") or "").startswith("history_")
                )
            ):
                recovered = dict(previous, faultRecovered=self.timeline_ms())
                self._view["fault"] = recovered
                events.append(
                    {"kind": "error", "reason": "原保护单及逐笔成交已核清。", **recovered}
                )
        self._save(*events, leg=leg, holding=None)
        if leg:
            self._entry_proofs.pop(leg, None)
        self._view["protection"] = None
        self._view["experimentStatus"] = "已核实交易所保护单成交，本币无余仓。"

    def _monitor(self, account):
        holding = self._state["holding"]
        symbol = check_symbol(holding["instId"])
        net = number(holding["net"], signed=True)
        if (
            account.flat()
            and holding.get("exitAt")
            and holding.get("openedAt")
            and type(self._binding.api) is DemoAPI
        ):
            self._protective_exit(holding)
            return
        account.confirmed(symbol, net)
        if account.orders:
            raise Rejected("存在未核实普通委托")
        covered = account.covered(holding, self._now())
        mark = account.positions[symbol].mark
        stopped = net * (mark - number(holding["normal"], positive=True)) <= 0
        expired = bool(holding.get("exitAt") and self._now() >= holding["exitAt"])
        if covered and not stopped and not expired:
            if self._view["state"] == "recovering":
                self._status("running", "上次会话余仓与保护已核实，继续监测")
            return
        reason = "已触及服务端保护价，优先只减仓退出" if stopped else PROTECTION_ERROR
        if expired:
            reason = "目标期结束，核实实际余仓后只减仓退出。"
        if (
            self._state["exitBlocked"]
            or not self._active.is_set()
            or self._binding.executor is None
        ):
            self._block("当前余仓需人工核实保护和退出状态，暂停新增。")
            return
        order = reduce_only(holding, account, self._now())
        close = intent(order, holding["decisionId"], mark, self._journal.session_id)
        if self._view.get("threeMinute"):
            close["threeExit"] = True
        self._submit(
            close,
            {"kind": "risk", "reason": reason},
            exitBlocked=True,
        )

    def _decide(self, account):
        try:
            decision = self._binding.decision()
        except (*INVALID_DATA, StopIteration, RuntimeError) as exc:
            self._fault(exc, "model")
            self._block(MODEL_ERROR)
            return
        signal = decision.forecast
        if (
            type(signal.at_ms) is not int
            or signal.at_ms <= 0
            or signal.at_ms % DAY
            or signal.at_ms > self._now() + HOUR
            or not 0 <= signal.probability_up <= 1
            or not signal.close.is_finite()
            or signal.close <= 0
        ):
            self._block("决策输入或模型输出无法核对，已暂停")
            return
        event = {
            "kind": "decision",
            "decisionId": uuid4().hex,
            **signal.evidence(
                self._now(),
                historical=self._binding.executor is None,
                fixture=self._binding.fixture,
            ),
            "model": self._view["model"] or "fixture",
            "side": "hold",
        }
        if self._binding.executor is None:
            # 已释放的历史概率不构成观望、买卖或任何其他策略方向。
            event.pop("side")
            event.update(result="research_only", reason=RESEARCH_ONLY, modelDigest=PIN)
            self._status("research_only", RESEARCH_ONLY, event)
            return
        if signal.at_ms <= self._state["lastSignal"]:
            return
        if not self._active.is_set():
            event.update(result="blocked", reason="预测期间已暂停，未提交委托")
            self._save(event, lastSignal=signal.at_ms)
            return
        if not decision.proposal:
            event.update(result="hold", reason=decision.reason)
            self._save(event, lastSignal=signal.at_ms)
            return
        try:
            order = opening(decision, account, self._now())
        except (Denied, ValueError, ArithmeticError):
            reason = "行情过期、资产或双重预算检查不通过，已暂停新增"
            self._save({**event, "result": "blocked", "reason": reason}, lastSignal=signal.at_ms)
            self._block(reason)
            return
        event.update(
            referencePx=amount(decision.proposal.entry.terms.mark),
            referenceAt=decision.proposal.quote_ms,
            result="intent",
            side="buy" if order.side == Side.LONG else "sell",
            reason=decision.reason,
            clOrdId=order.client_id,
        )
        self._submit(
            intent(
                order,
                event["decisionId"],
                decision.proposal.entry.terms.mark,
                self._journal.session_id,
            ),
            event,
            quote_ms=decision.proposal.quote_ms,
            lastSignal=signal.at_ms,
            exitBlocked=False,
        )

    @staticmethod
    def _retryable_read(exc):
        return sample_retry(exc) or (
            isinstance(exc, DemoError)
            and not exc.unknown
            and getattr(exc, "demo_trace", ("",))[0]
            in ("TIME", "CONFIG", "BALANCE", "POSITIONS", "ORDERS", "ALGOS")
            and (
                exc.kind in fault.TRANSIENT
                or (
                    exc.kind == "balance"
                    and exc.diagnostic
                    in (
                        "time_account_ahead",
                        "time_usdt_ahead",
                        "time_other_ahead",
                        "time_position_ahead",
                        "time_pending_ahead",
                    )
                )
            )
        )

    def _recheckable(self):
        # 原进程已受理且已绑定两个编号才允许等待读取恢复。未知写入、撤单中或重启认领均不适用。
        api = self._binding.api
        if self._review or api._unknown or api._unresolved_ids or self._state.get("openOrders"):
            return False
        found = False
        for leg in self._state.get("book", {}).values():
            p = leg.get("pending")
            if leg.get("issue") or (leg.get("exitBlocked") and not p):
                return False
            if not p:
                continue
            found = True
            key = p["body"]["clOrdId"]
            if (
                p["state"] != "accepted"
                or p.get("cancelRequested")
                or p["sessionId"] != self._journal.session_id
                or key not in api._owned
                or not p.get("ordId")
                or p["ordId"] != api._ids.get(key)
                or bool(p["body"]["reduceOnly"]) != bool(leg.get("exitBlocked"))
            ):
                return False
        return found == bool(self._state["pending"]) == bool(self._view["pending"])

    def _await_confirmation(self):
        retry = self._recovery
        if retry.get("manual"):
            return
        self._active.clear()
        self._binding.api.pause()
        retry.update(generation=retry["generation"] + 1, manual=True, checks=0)
        self._interrupt_scan()
        self._status(
            "blocked",
            "保护单读取未通过，已暂停。请确认复核原会话，核清前禁止提交。"
            if retry.get("protection_sample")
            else "只读复核已超时，执行已暂停。请确认后重新复核原会话。",
        )

    def recover(self, *, confirmed=False):
        with self._lock:
            retry = self._recovery
            if (
                confirmed is not True
                or not retry
                or not retry.get("manual")
                or self._active.is_set()
                or retry["binding"] is not self._binding
                or retry["session"] != self._journal.session_id
                or not self._recheckable()
                or not self._binding.api.resume_checks(
                    retry["generation"], self._strategy, self._closing.is_set()
                )
            ):
                raise Rejected("原会话状态有变，不能恢复执行")
            retry.update(manual=False, failures=0, checks=0, started=self.timeline_ms())
            self._active.set()
            self._status("recovering", "已确认重新复核，连续两次核实前禁止提交。")
            return self.tick()

    def _protection_sample(self, exc):
        # 只为本进程已核实的原仓保留手动复核，单次异常不能证明交易所保护仍有效。
        trace = getattr(exc, "demo_trace", None)
        if not (
            self._stage == "account"
            and isinstance(exc, DemoError)
            and exc.kind == "validation"
            and not exc.code
            and not exc.unknown
            and trace
            and trace[0] == "ALGOS"
            and trace[2] == 200
            and exc.diagnostic
            in {
                "algo_rows",
                "algo_page",
                "algo_ctime",
                "algo_utime",
                "algo_sz",
                "algo_sltriggerpx",
                "algo_slordpx",
            }
            and not self._closing.is_set()
            and not self._state.get("finishing")
            and not self._state.get("exitBlocked")
            and not self._original_legs
            and not self._state.get("pending")
            and not self._receipt_faults
            and self._state.get("book")
        ):
            return False
        for symbol, leg in self._state["book"].items():
            held = leg.get("holding")
            pair = self._entry_proofs.get(symbol)
            if not held or not pair or leg.get("pending"):
                return False
            pending, receipt_view, stop_id = pair
            key = held["clOrdId"]
            api = self._binding.api
            if (
                pending["sessionId"] != self._journal.session_id
                or pending["body"]["clOrdId"] != key
                or key not in api._owned
                or not stop_id
                or pending["body"]["reduceOnly"]
                or not receipt_view.terminal
                or receipt_view.order_id != api._ids.get(key)
                or receipt_view.cumulative != abs(number(held["net"], signed=True))
            ):
                return False
        return True

    def _hold_read(self, exc):
        sample = self._protection_sample(exc)
        if (
            not self._view.get("threeMinute")
            or not self._binding.experiment
            or (
                self._stage not in ("account", "recheck")
                and not (sample_retry(exc) and self._stage in ("market", "bills", "protect"))
                and not (
                    self._stage in ("market", "bills", "protect")
                    and getattr(exc, "demo_trace", ("",))[0] in ("TIME", "CONFIG")
                )
            )
            or not (sample or self._retryable_read(exc))
            or not (self._active.is_set() or (self._recovery or {}).get("manual"))
            or not self._recheckable()
        ):
            return False
        if not self._recovery:
            if not self._view["verified"] or not self._view.get("account"):
                return False
            generation = self._binding.api.suspend_writes()
            if generation is None:
                return False
            self._recovery = {
                "generation": generation,
                "binding": self._binding,
                "session": self._journal.session_id,
                "started": self.timeline_ms(),
                "failures": 0,
                "checks": 0,
            }
            # 账户只读短断发生在本轮下一笔意图登记之前。仅保留同进程、同一轮、
            # 尚未提交的候选及未扫队列。复核两次后，下一次 tick 仍须重新走原时限、
            # 盘口、合约、预算和发送前专户复核。已登记的原单绝不会进入等待队列。
            retain = (
                self._stage == "account"
                and not self._closing.is_set()
                and exc.kind in fault.TRANSIENT
                and not self._receipt_faults
                and self._scan is not None
                and 0 <= self.timeline_ms() - self._scan.at < market.WINDOW_MS
                and bool(self._scan.waiting or (self._scan.queue and not self._scan.done))
            )
            if not retain:
                self._interrupt_scan()
                self._scan = None
                # 900 秒也共用读取恢复和写入暂停，但没有三分钟扫描面板。
                # 向其投影空数组会令旧管理端持续拒绝整份持仓快照。
                if self._view.get("horizonSeconds") != 900:
                    self._view.update(
                        threeScan=None,
                        threePoints=[],
                        scanRows=[],
                        scanQueued=[],
                        scanWaiting=[],
                        publicFilters={},
                    )
        retry = self._recovery
        retry["checks"] = 0
        retry["failures"] += 1
        expired = retry["failures"] > 12 or not 0 <= self.timeline_ms() - retry["started"] <= 90000
        self._view.update(
            verified=False,
            account=None,
            portfolio=None,
            pnl=None,
            reason="暂缓提交，正在校时并复核账户、仓位及保护。",
        )
        self._fault(
            exc, "account", pending=bool(self._state["pending"]), blocking=True, read_hold=True
        )
        if sample:
            retry["protection_sample"] = True
            self._await_confirmation()
        elif expired:
            self._await_confirmation()
        return True

    def _recovery_book(self, account, evidence):
        # 只读投影，不认领新仓、不写入成交、不撤余单。第二次完整核对通过后由原路径一次性入账。
        book = self._state.get("book", {}).copy()
        terminal = {}
        exits_only = self._fast_finish and self._closing.is_set() and self._binding.api._exits_only
        for symbol, leg in tuple(book.items()):
            pending = leg.get("pending")
            if not pending:
                continue
            receipt_view = evidence.get(symbol)
            if not receipt_view or not receipt_view.terminal:
                if exits_only:
                    # 只减仓复核不释放任何席位。原单未决的币不参与其他币的只读投影。
                    del book[symbol]
                    continue
                return None
            if receipt_view.order_id != pending["ordId"]:
                raise Rejected("回执编号不符")
            scope = portfolio.scoped(account, symbol)
            try:
                updated, held, _ = reconcile(
                    pending, receipt_view, scope, leg.get("holding"), self._binding.source
                )
            except ReceiptCheck as exc:
                if not exits_only or not exc.retry:
                    raise
                self._receipt_wait(symbol, pending, exc)
                del book[symbol]
                continue
            if updated or (held and pending["body"]["reduceOnly"]):
                raise Rejected("原委托仍有未核实余量")
            if held:
                held["average"] = amount(scope.positions[symbol].average)
                book[symbol] = dict(leg, holding=held, pending=None)
            else:
                del book[symbol]
            terminal[symbol] = (receipt_view, held["average"] if held else None)
        retry = self._recovery
        if "terminal" in retry and terminal != retry["terminal"]:
            if not (self._fast_finish and retry["terminal"].items() <= terminal.items()):
                raise Rejected("终态证据发生变化")
            retry["checks"] = 0
        retry["terminal"] = terminal
        return book

    def _confirm_read(self, account, evidence):
        def lock(code):
            error = DemoError("validation", "原执行条件未核实")
            error.diagnostic = code
            raise error

        self._stage = "recheck"
        retry = self._recovery
        self._journal.check()
        if not 0 <= self.timeline_ms() - retry["started"] <= 90000:
            self._await_confirmation()
        if (
            (not self._active.is_set() and not retry.get("manual"))
            or not self._recheckable()
            or self._binding is not retry["binding"]
            or self._journal.account != self._binding.account
            or self._journal.session_id != retry["session"]
            or self._view["sessionId"] != retry["session"]
            or (
                not self._closing.is_set()
                and self._binding.api._target_percent != exploration.target_of(self._state)
            )
            or any(
                self._view.get(key, default) != self._state.get(key, default)
                for key, default in (
                    ("fullBudget", False),
                    ("sizingSha256", None),
                    ("notionalPercent", 0),
                )
            )
            or self._binding.api._unknown
            or self._view.get("featureSha256") != self._state.get("featureSha256")
            or self._view.get("reviewSha256") != self._state.get("reviewSha256")
            or (
                self._state.get("fifteen")
                and not self._closing.is_set()
                and (
                    not self._fifteen
                    or self._binding.api._fifteen is not self._fifteen
                    or self._state.get("intentRecord")
                    != self._fifteen.record(self._view["startedAt"])
                )
            )
            or self._state.get("strategyRecord")
            != (
                {
                    "startedAt": self._view["startedAt"],
                    "strategy": self._strategy.identity,
                    "entry": self._strategy.rule.entry(),
                }
                if self._strategy
                else None
            )
        ):
            lock("recheck_auth")
        try:
            book = self._recovery_book(account, evidence)
            if book is None:
                retry["checks"] = 0
                return False
            isolated = {
                sym
                for sym, leg in self._state.get("book", {}).items()
                if leg.get("pending") and sym not in retry["terminal"]
            }
            if isolated:
                account = replace(
                    account,
                    positions={s: p for s, p in account.positions.items() if s not in isolated},
                    orders=[r for r in account.orders if r["instId"] not in isolated],
                    stops=[r for r in account.stops if r["instId"] not in isolated],
                )
            budget_state, reductions = portfolio.maintenance(
                account,
                book,
                self._now(),
                limit=self._capacity,
                cash=self._state.get("fullBudget") is True,
            )
            if reductions or budget_state == "available":
                raise Rejected(portfolio.NO_CAPACITY)
        except ReceiptCheck as exc:
            if not exc.retry:
                lock("recheck_book")
            retry["checks"] = 0
            return False
        except Rejected as exc:
            lock("recheck_risk" if str(exc) == portfolio.NO_CAPACITY else "recheck_book")
        if retry.get("protection_sample"):
            if self._closing.is_set() or not book or account.orders or isolated:
                lock("algo_evidence")
            # 复查实仓之前核准的保护编号和逐笔成交。两轮都必须和同一份原始证据相符。
            checked_at = self.timeline_ms()
            for symbol, leg in book.items():
                held = leg["holding"]
                pos = account.positions[symbol]
                original, settled, stop_id = self._entry_proofs[symbol]
                if self._lookup(original) != settled:
                    lock("algo_evidence")
                stop = portfolio.scoped(account, symbol).stops[0]
                if stop["algoId"] != stop_id:
                    lock("algo_evidence")
                if exploration.exit_signal(
                    self._fifteen or self._strategy, pos.net, pos.average, pos.mark
                ) or (pos.net * (pos.mark - number(held["normal"], positive=True)) <= 0):
                    lock("algo_expired")
            if not 0 <= self.timeline_ms() - checked_at <= QUOTE_MS:
                lock("recheck_timeout")
            if any(self._now() >= leg["holding"]["exitAt"] for leg in book.values()):
                lock("algo_expired")
            self._journal.check()
            if not 0 <= self.timeline_ms() - retry["started"] <= 90000:
                self._await_confirmation()
        if retry.get("manual"):
            return False
        retry["checks"] += 1
        if retry["checks"] < 2:
            return False
        closing = self._closing.is_set()
        if not self._binding.api.release_writes(retry["generation"], self._strategy, closing):
            lock("recheck_auth")
        self._recovery = None
        row = dict(self._view["fault"], faultRecovered=self.timeline_ms())
        self._view.update(verified=True, fault=row)
        reason = (
            "连续两次对账通过，仅继续收尾。"
            if closing
            else "连续两次对账通过，继续原授权并优先核对到期仓。"
        )
        self._status(
            "finishing" if closing else "running",
            reason,
            {"kind": "error", "reason": reason, **row},
        )
        return True

    def _receipt_wait(self, symbol, pending, exc):
        # 只读暂缺由原币的 pending 预占，不能改变会话授权或消除其他原因的硬锁。
        # 收尾只记录未决原号的只读进度，不解除未知提交、撤单或归属冲突的原有硬锁。
        retry = (isinstance(exc, ReceiptCheck) and exc.retry) or (
            isinstance(exc, DemoError)
            and (exc.kind in fault.TRANSIENT | {"not_found"} or sample_retry(exc))
            and not exc.unknown
        )
        temporary = bool(
            retry
            and pending
            and pending.get("ordId")
            and pending["state"] == "accepted"
            and not pending.get("cancelRequested")
            and pending["sessionId"] == self._journal.session_id
            and pending["body"]["clOrdId"] in self._binding.api._owned
            and pending["ordId"] == self._binding.api._ids.get(pending["body"]["clOrdId"])
            and pending["body"]["clOrdId"] not in self._binding.api._unresolved_ids
        )
        tracked = bool(
            pending
            and pending["state"] == "unknown"
            and pending["body"]["clOrdId"] in self._binding.api._unresolved_ids
        )
        if temporary or ((self._state.get("finishing") or tracked) and pending and retry):
            key = pending["body"]["clOrdId"]
            if (
                getattr(exc, "reserved_qty", None)
                and self._binding.api._ids.get(key) == pending["ordId"]
            ):
                self._proofs[key] = exc.reserved_qty
            # 每个原号独立记账，避免一次核验成功消除别的未决或硬锁。
            previous = self._receipt_faults.get(key)
            row = fault.details(exc, "receipt", self.timeline_ms(), previous, pending=True)
            self._receipt_faults[key] = row
            if row["faultCount"] in (1, 3) or row["faultCount"] % 10 == 0:
                self._save({"kind": "error", "instId": symbol, "reason": fault.message(row), **row})
            self._view["experimentStatus"] = (
                symbol + " · 原委托只读核验中，预占席位与预算，不重发。"
            )
        else:
            self._fault(exc, "receipt", pending=True)
            self._leg_issue(symbol, UNRESOLVED)

    def _portfolio_tick(self):
        book = self._state.get("book", {})
        if book and self._state.get("bookContract") != exploration.CONTRACT:
            raise Rejected(portfolio.UNVERIFIED)
        if (
            not book
            and self._fifteen
            and self._active.is_set()
            and not self._closing.is_set()
            and not self._state.get("finishing")
            and not self._state.get("pending")
            and self._view.get("verified")
            and not self._review
            and not self._recovery
        ):
            self._fifteen.before_account(self)
        # 每笔按原合约、原编号对账。一个币暂时查不到，其他币仍要检查只减仓条件。
        evidence = {}
        self._proofs.clear()
        due = {}
        for symbol, leg in book.items():
            if pending := leg.get("pending"):
                prior = self._receipt_faults.get(pending["body"]["clOrdId"])
                if self._fast_finish and prior and not self._recovery:
                    wait = min(8000, 500 * 2 ** min(4, prior["faultCount"] - 1))
                    if 0 <= self.timeline_ms() - prior["faultLast"] < wait:
                        continue
                due[symbol] = pending
        batch = self._fast_finish and due and self._closing.is_set()
        operation = (
            self._binding.api.receipt_reads([restore(p) for p in due.values()])
            if batch
            else nullcontext()
        )
        if batch:
            self._stage = "account"
        with operation:
            self._stage = "receipt"
            for symbol, pending in due.items():
                try:
                    evidence[symbol] = self._lookup(pending)
                except DemoError as exc:
                    if not sample_retry(exc) and exc.kind not in (
                        "network",
                        "timeout",
                        "rate_limit",
                        "protocol",
                        "validation",
                        "not_found",
                    ):
                        raise
                    self._receipt_wait(symbol, pending, exc)
                except (Rejected, ValueError, ArithmeticError, KeyError) as exc:
                    self._receipt_wait(symbol, pending, exc)
        account = self._read_account()
        recovering = bool(self._recovery)
        if recovering and not self._confirm_read(account, evidence):
            return self.snapshot()
        reviews = []
        ready = []
        for symbol in sorted(book):
            leg = book[symbol]
            try:
                self._stage = "protect"
                if self._portfolio_leg(
                    symbol, portfolio.scoped(account, symbol), evidence.get(symbol), ready
                ):
                    reviews.append(symbol)
            except LostControl:
                raise
            except ReceiptCheck as exc:
                self._receipt_wait(symbol, book[symbol].get("pending"), exc)
            except INVALID_DATA as exc:
                if self._stage == "account" and self._retryable_read(exc):
                    raise
                if isinstance(exc, DemoError) and exc.kind in (
                    "permission",
                    "authentication",
                    "account",
                    "clock",
                    "ip",
                    "environment",
                    "redirect",
                ):
                    raise
                if isinstance(exc, DemoError):
                    exc.market_symbol = symbol
                    if (
                        not exc.unknown
                        and exc.kind in fault.TRANSIENT | {"not_found"}
                        and leg.get("holding")
                        and not leg.get("pending")
                        and not leg.get("issue")
                        and portfolio.scoped(account, symbol).flat()
                    ):
                        # 仅实仓已消失时查询原保护单。保留账本敞口，实仓集不一致期间禁止新增。
                        self._fault(exc, "protect")
                        self._view["experimentStatus"] = (
                            symbol + " · 正在核对原保护单及成交，暂缓新增。"
                        )
                        continue
                row = self._fault(exc, "protect", pending=bool(leg.get("pending")))
                # 只显示已登记的检查项，不透传响应或异常。
                check = (row or {}).get("faultCheck") or ""
                if check.startswith("history_"):
                    reason = f"{symbol} · {fault.CHECKS[check]}，仅只读核对，不重发。"
                else:
                    reason = "本币回执、余仓或保护待核实，禁止重发。"
                self._leg_issue(symbol, reason)

        # 核对的是本次调用之前的原号。新委托不能继承旧委托的证明或故障。
        for symbol, old in book.items():
            p = old.get("pending")
            if not p or p["body"]["clOrdId"] not in self._receipt_faults:
                continue
            current = self._state["book"].get(symbol, {})
            scope = portfolio.scoped(account, symbol)
            if current.get("pending") or current.get("issue") or scope.orders:
                continue
            held = current.get("holding")
            if not (scope.covered(held, self._now()) if held else scope.flat()):
                continue
            row = dict(
                self._receipt_faults.pop(p["body"]["clOrdId"]), faultRecovered=self.timeline_ms()
            )
            self._save(
                {
                    "kind": "error",
                    "instId": symbol,
                    "reason": "原委托终态、逐笔成交、净仓与保护已核实。",
                    **row,
                }
            )
        self._proofs = {
            key: value for key, value in self._proofs.items() if key in self._receipt_faults
        }
        if ready and self._active.is_set():
            self._finish_wave(ready)
        if (
            self._view.get("pairManifest")
            and self._fifteen
            and self._active.is_set()
            and not self._closing.is_set()
        ):
            self._fifteen.poll(self)
        if self._active.is_set() and self._state.get("book"):
            self._review_positions(account, reviews, recovering, initial_book=book)
        self._account(account)
        book = self._state.get("book", {})
        if self._state.get("finishing"):
            return self._finish_flat(account)
        if self._active.is_set() and not recovering:
            if not book and not account.flat():
                self._block("专户存在未认领仓位、挂单或保护单，停止新增。")
            elif self._state.get("fifteen"):
                if self._fifteen is not None:
                    self._fifteen.flat_account = account if not book and account.flat() else None
                    self._fifteen.step(self, account)
            else:
                self._three_step(account)
        # 提交本身不会改变最后的实仓快照。仍需明确显示承诺和在途风险。
        self._view["portfolio"] = portfolio.summary(
            account,
            self._state.get("book", {}),
            self._now(),
            limit=self._capacity,
            cash=self._state.get("fullBudget") is True,
            proofs=self._proofs,
        )
        return self.snapshot()

    def _review_positions(self, account, symbols, recovering, *, initial_book=None):
        # 先处理触发保护的仓位，再核对组合。多币同轮共用一次账户基准，不因排在前面的币退出而误判余仓。
        self._stage = "protect"
        book = self._state["book"]
        problem = None
        reductions = {}
        try:
            risk_book = portfolio.reserve_view(account, book, self._proofs, self._now())
            budget_state, reductions = portfolio.maintenance(
                account,
                risk_book,
                self._now(),
                limit=self._capacity,
                cash=self._state.get("fullBudget") is True,
            )
            if budget_state == "available" and not reductions:
                problem = budget_state
        except portfolio.PortfolioCheck as exc:
            problem = exc.code
        except Rejected:
            problem = "risk_data"
        # 先处理明确超出维持线的仓位。只对本人当前授权且已结算的原仓执行。
        # 退出未核清前，原账本保留全额预占，不能使用预期释放的额度。
        if reductions:
            if recovering or self._review or self._binding.api._unknown or self._state["pending"]:
                problem = next(iter(reductions.values()))
            elif not self._closing.is_set():
                for symbol, code in reductions.items():
                    holding = book[symbol]["holding"]
                    if holding["clOrdId"] in self._original_legs or not self._active.is_set():
                        return
                    self._close_leg(
                        symbol, portfolio.scoped(account, symbol), holding, review.REASONS[code]
                    )
                    if self._review or self._binding.api._unknown:
                        return
                symbols = [s for s in symbols if s not in reductions]
        if not symbols:
            return
        if self._view.get("pairManifest") and self._fifteen:
            # 只允许本次快照后新受理的单币只减仓进入独立续持检查。未知、旧在途仍全局阻断。
            if (
                getattr(self._fifteen, "bounded", None)
                and initial_book
                and not recovering
                and self._state.get("pending")
                and (problem == "pending_order" or (not problem and reductions))
                and not any(leg.get("pending") for leg in initial_book.values())
                and not self._review
                and not self._binding.api._unknown
            ):
                self._fifteen.review_due(
                    self, account, symbols, blocked=False, initial_book=initial_book
                )
                return
            self._fifteen.review_due(
                self,
                account,
                symbols,
                blocked=bool(
                    problem
                    or reductions
                    or recovering
                    or self._review
                    or self._binding.api._unknown
                    or self._closing.is_set()
                ),
            )
            return
        if self._state.get("fifteen"):
            for symbol in symbols:
                leg = book[symbol]
                held = leg["holding"]
                scope = portfolio.scoped(account, symbol)
                now = self._now()
                code, facts, row = "risk", {}, None
                if (
                    not (
                        problem
                        or self._review
                        or recovering
                        or self._binding.api._unknown
                        or self._closing.is_set()
                    )
                    and self._fifteen
                    and scope.covered(held, now)
                    and self._active.is_set()
                ):
                    current = "long" if scope.positions[symbol].net > 0 else "short"
                    code, facts, row = self._fifteen.renew(
                        symbol, leg, now, book, current, self._binding.api
                    )
                if not self._active.is_set():
                    return
                if self._closing.is_set():
                    code = "finish"
                reason = review.explain(code, facts)
                event = {
                    "kind": "risk",
                    "instId": symbol,
                    "decisionId": held["decisionId"],
                    "reviewCode": code,
                    "previousExitAt": held["exitAt"],
                    "reviewedAt": self.timeline_ms(),
                    "reason": reason,
                    **facts,
                }
                if code == "renew":
                    self._save(
                        {**event, "nextReviewAt": row["reviewAt"], "reviewId": row["decisionId"]},
                        leg=symbol,
                        holding={**held, "exitAt": row["reviewAt"]},
                        extensions=leg.get("extensions", 0) + 1,
                        weakWindows=facts.get("weakWindows", 0),
                        reviewedAt=event["reviewedAt"],
                    )
                    self._view["experimentStatus"] = reason
                else:
                    if self._state.get("reviewSha256") == fifteen.DYNAMIC and row:
                        self._save(
                            event,
                            leg=symbol,
                            exitSignal={
                                "key": row["forecastKeySha256"],
                                "end": row["targetEnd"],
                                "expected": row["expectedReturnBps"],
                            },
                        )
                    else:
                        self._save(event)
                    self._close_leg(symbol, scope, held, reason)
            return
        model = None
        if (
            not (problem or self._review or self._binding.api._unknown)
            and not recovering
            and not self._closing.is_set()
        ):
            try:
                model = three.load(self._home or data_home())
            except INVALID_DATA as exc:
                self._fault(exc, "model")
        recent, due = self._journal.three_history(self.timeline_ms())
        for symbol in symbols:
            if not self._active.is_set():
                return
            self._check()
            leg = book[symbol]
            held = leg["holding"]
            facts, events = {}, []
            if self._closing.is_set():
                code = "finish"
            elif recovering:
                code = "recovery"
            elif self._binding.api._unknown:
                code = "unknown_order"
            elif self._review or problem:
                code = problem or "manual"
            else:
                code, facts, events = review.decision(
                    self._binding.api,
                    model,
                    leg,
                    self._strategy,
                    recent.get(symbol),
                    due.get(symbol, ()),
                    self._binding.fixture,
                    self._fault,
                    cost_aware=self._state.get("reviewSha256") in exploration.COST_POLICIES,
                )
            if not self._active.is_set():
                return
            if self._closing.is_set():
                code = "finish"
            if (
                code == "renew"
                and not held["exitAt"] <= self._now() < held["exitAt"] + review.GRACE
            ):
                code = "stale"
            next_at = held["exitAt"] + three.STEP if code == "renew" else None
            stamp = self.timeline_ms()
            count = leg.get("extensions", 0) + int(code == "renew")
            event = dict(
                kind="risk",
                instId=symbol,
                decisionId=held["decisionId"],
                reviewCode=code,
                previousExitAt=held["exitAt"],
                nextReviewAt=next_at,
                reviewedAt=stamp,
                firstOpenedAt=held["openedAt"],
                extensions=count,
                reason=review.explain(code, facts),
                **facts,
            )
            if events:
                events[0]["reason"] = (
                    review.explain(code, facts)
                    if "probabilityUp" in events[0]
                    else events[0]["reason"]
                )
                if self._scan and "probabilityUp" in events[0]:
                    self._scan.recent[symbol] = events[0]
                    self._scan.due.pop(symbol, None)
            if next_at:
                self._save(
                    *events,
                    event,
                    leg=symbol,
                    holding={**held, "exitAt": next_at},
                    extensions=count,
                    weakWindows=facts.get("weakWindows", 0),
                    holdStart=held["exitAt"],
                    holdEdge=events[0]["expectedReturnBps"],
                    holdFee=facts["holdFeeBps"],
                    holdSpread=facts["holdSpreadBps"],
                    holdSlip=facts["holdSlippageBps"],
                    reviewedAt=stamp,
                )
                self._view["experimentStatus"] = event["reason"]
            else:
                if (
                    self._state.get("reviewSha256") == exploration.DYNAMIC_REVIEW
                    and events
                    and "probabilityUp" in events[0]
                    and code in ("flat", "reverse")
                ):
                    signal = events[0]
                    self._save(
                        *events,
                        event,
                        leg=symbol,
                        exitSignal={
                            "key": signal["forecastKeySha256"],
                            "end": signal["targetEnd"],
                            "expected": signal["expectedReturnBps"],
                        },
                    )
                else:
                    self._save(*events, event)
                self._close_leg(symbol, portfolio.scoped(account, symbol), held, event["reason"])

    def _leg_issue(self, symbol, reason):
        self._review = True
        leg = self._state["book"][symbol]
        if leg.get("issue") != reason:
            self._save(
                {"kind": "risk", "instId": symbol, "reason": reason}, leg=symbol, issue=reason
            )
        self._view["experimentStatus"] = reason

    def _watch_pending(self, symbol, account, pending):
        """净仓先于回执出现时独立核查保护。缺单据不得猜测成交，也不能静默等待。"""
        leg = self._state["book"][symbol]
        now = self.timeline_ms()
        risk = portfolio.pending_risk(account, leg, now)
        if risk != leg.get("protectionAlert"):
            self._save(
                {
                    "kind": "risk",
                    "instId": symbol,
                    "decisionId": pending["decisionId"],
                    "reason": risk or "在途净仓风险已变化，仍按原号核查回执。",
                },
                leg=symbol,
                protectionAlert=risk,
            )
        if risk:
            self._view["experimentStatus"] = symbol + " · " + risk
        return risk

    def _portfolio_leg(self, symbol, account, evidence, ready):
        leg = self._state["book"][symbol]
        pending, holding = leg.get("pending"), leg.get("holding")
        if pending:
            if account.positions and (evidence is None or not evidence.terminal):
                risk = self._watch_pending(symbol, account, pending)
                if evidence is None and risk:
                    try:
                        evidence = demo_pending.recover(
                            self._binding,
                            self._journal.session_id,
                            leg,
                            account,
                            self._receipt_faults.get(pending["body"]["clOrdId"], {}),
                        )
                        if evidence:
                            account = portfolio.scoped(self._read_account(), symbol)
                    except DemoError as exc:
                        if exc.unknown or exc.kind not in fault.TRANSIENT | {"not_found"}:
                            raise
                        self._view["experimentStatus"] = symbol + " · " + risk + " 交叉查询暂缺。"
                        return
            if evidence is None:
                # 每个暂缺原因均由 _receipt_wait 独立追踪；没有任何证据时不得略过阻断。
                if pending["body"]["clOrdId"] not in self._receipt_faults and not leg.get("issue"):
                    self._leg_issue(symbol, UNRESOLVED)
                return
            try:
                updated, holding, events = reconcile(
                    pending, evidence, account, holding, self._binding.source
                )
            except Rejected:
                self._watch_pending(symbol, account, pending)
                raise
            # 防重只与当前未决原号绑定。已核清终态且数量严格减少时，按余量继续退出。
            residual = bool(not updated and holding and pending["body"]["reduceOnly"])
            progress = residual and evidence.cumulative > 0
            adjustment = {}
            if (
                holding
                and not updated
                and not pending["body"]["reduceOnly"]
                and leg.get("inventoryPin")
            ):
                if evidence.cumulative == 0:
                    adjustment = self._restore_increase(pending)
                else:
                    adjustment = {
                        "partialEntry": evidence.cumulative
                        < number(pending["body"]["sz"], positive=True)
                    }
            if holding and not updated and not pending["body"]["reduceOnly"]:
                holding["average"] = amount(account.positions[symbol].average)
            if events:
                self._save(
                    *events,
                    leg=symbol,
                    pending=updated,
                    holding=holding,
                    report=evidence.state,
                    filled=amount(evidence.cumulative),
                    **adjustment,
                    issue=None,
                    **({"protectionAlert": None} if not updated else {}),
                    **({"exitBlocked": not progress, "residualExit": progress} if residual else {}),
                )
            if updated:
                if (
                    self._active.is_set()
                    and self._binding.executor
                    and not self._closing.is_set()
                    and not updated["body"]["reduceOnly"]
                    and not updated["cancelRequested"]
                    and updated["sessionId"] == self._journal.session_id
                    and updated["body"]["clOrdId"] in self._binding.api._owned
                ):
                    # 只撤本进程确认拥有的在途 IOC 余量。重启后仅查询原单。
                    self._save(
                        {"kind": "risk", "instId": symbol, "reason": "正在请求撤销本币剩余委托。"},
                        leg=symbol,
                        pending={**updated, "cancelRequested": True},
                    )
                    self._check()
                    key = updated["body"]["clOrdId"]
                    result = self._binding.executor.cancel(symbol, key)
                    self._source(result)
                    if accepted(result, key) != updated["ordId"]:
                        raise Rejected(portfolio.UNVERIFIED)
                return
            self._binding.api._terminal_verified(pending["body"]["clOrdId"], evidence.order_id)
            if holding and not pending["body"]["reduceOnly"]:
                if account.covered(holding, self._now()):
                    self._entry_proofs[symbol] = (
                        deepcopy(pending),
                        evidence,
                        account.stops[0]["algoId"],
                    )
            else:
                self._entry_proofs.pop(symbol, None)
            self._view["experimentStatus"] = (
                "模拟成交已核实，逐币检查保护与退出条件。"
                if holding
                else "原委托已核实，本币无余仓。"
            )
            if not holding:
                return
            leg = self._state["book"][symbol]
        if not holding:
            return
        if account.flat():
            self._protective_exit(holding, leg=symbol)
            return
        pos = account.positions.get(symbol)
        account.confirmed(symbol, number(holding["net"], signed=True))
        if pos.average != number(holding["average"], positive=True) or account.orders:
            raise Rejected(portfolio.UNVERIFIED)
        now = self._now()
        covered = account.covered(holding, now)
        if leg.get("exitBlocked"):
            # 拒绝或零成交不能按 tick 循环重试。新授权只接受本进程原仓或已核实保护。
            owned = holding["clOrdId"] in self._binding.api._owned
            if not (
                (covered or owned)
                and self._fast_finish
                and self._closing.is_set()
                and self._active.is_set()
                and self._binding.executor
                and symbol in self._retry_exits
            ):
                message = (
                    "原减仓未成交，须暂停并重新确认收尾。"
                    if covered
                    else ("原减仓未成交，余仓保护未核实，请立即人工核查。")
                )
                self._leg_issue(symbol, message)
                return
            self._retry_exits.remove(symbol)
            self._save(leg=symbol, exitBlocked=False, residualExit=True, issue=None)
            leg = self._state["book"][symbol]
        if holding["clOrdId"] in self._original_legs and not covered:
            self._leg_issue(symbol, "原仓保护归属未核实，只观察，须人工核对。")
            return
        if leg.get("residualExit"):
            if self._active.is_set() and self._binding.executor:
                self._close_leg(symbol, account, holding, "原减仓终态已核清，仅处理已核实的余仓。")
            else:
                self._leg_issue(symbol, "仍有减仓余量，须确认恢复原仓收尾。")
            return
        stopped = pos.net * (pos.mark - number(holding["normal"], positive=True)) <= 0
        signal = exploration.exit_signal(
            self._fifteen or self._strategy, pos.net, pos.average, pos.mark
        )
        if covered and not stopped and signal:
            if not self._active.is_set() or not self._binding.executor:
                self._leg_issue(symbol, "本币触及策略退出线，须确认恢复收尾或自行核实。")
                return
            self._close_leg(symbol, account, holding, review.REASONS[signal])
            return
        expired = now >= holding["exitAt"]
        if (
            covered
            and not stopped
            and expired
            and self._active.is_set()
            and self._binding.executor
            and (
                (self._fifteen is not None and self._fifteen.mode != fifteen.SINGLE)
                or self._state.get("reviewSha256") in exploration.REVIEWS
            )
            and self._view.get("reviewSha256") == self._state.get("reviewSha256")
            and not self._closing.is_set()
            and holding["clOrdId"] not in self._original_legs
        ):
            return True
        if (
            covered
            and self._fast_finish
            and self._active.is_set()
            and self._closing.is_set()
            and not stopped
        ):
            ready.append((symbol, account, holding))
            return
        if covered and not stopped and not expired:
            if leg.get("issue"):
                self._save(leg=symbol, issue=None)
            return
        if not self._active.is_set() or not self._binding.executor:
            self._leg_issue(symbol, "本币需要退出，须确认恢复收尾或自行核实。")
            return
        reason = (
            PROTECTION_ERROR
            if not covered
            else (
                "本币触及本机保护价，仅退出实际余仓。"
                if stopped
                else "本币目标到期，仅退出实际余仓。"
            )
        )
        self._close_leg(symbol, account, holding, reason)

    def _finish_wave(self, ready):
        """先写入各币意图再并发传输。进程中断后只查原号，不恢复这次授权。"""
        api = self._binding.executor
        intents = {}
        for symbol, account, holding in ready:
            self._check()
            pos = account.positions[symbol]
            p = intent(
                reduce_only(holding, account, self._now()),
                holding["decisionId"],
                pos.mark,
                self._journal.session_id,
            )
            p.update(threeExit=True, exitAt=holding["exitAt"])
            intents[p["body"]["clOrdId"]] = (p, self._state["book"][symbol], pos.average)
        for pending, _, _ in intents.values():
            symbol = pending["body"]["instId"]
            self._save(
                {
                    "kind": "risk",
                    "reason": "已确认立即收尾，仅退出核实的原仓。",
                    "instId": symbol,
                    "decisionId": pending["decisionId"],
                },
                order_event(pending, "intent"),
                leg=symbol,
                pending=pending,
                exitBlocked=True,
                quantity=pending["body"]["sz"],
                filled="0",
            )
        self._stage = "account"
        try:
            self._check()
            results = api.finish_exits([(p["body"], avg) for p, _, avg in intents.values()])
        except INVALID_DATA as exc:
            if any(k in api._submitted or k in api._ids for k in intents):
                raise
            results = dict.fromkeys(intents, (None, exc))
        fatal = None
        for key, (p, prior, _) in intents.items():
            symbol = p["body"]["instId"]
            sent, result = results[key]
            if sent is None and key not in api._submitted and key not in api._ids:
                self._save(
                    dict(order_event(p, "rejected"), reason="收尾提交前核验未通过，未发送。"),
                    leg=symbol,
                    pending=None,
                    **{k: prior.get(k) for k in ("quantity", "filled", "exitBlocked", "report")},
                )
                if isinstance(result, DemoError) and result.kind == "validation":
                    self._leg_issue(symbol, "收尾前原仓已变化，未提交，须重新核实。")
                else:
                    fatal = result
                continue
            if isinstance(result, Exception):
                self._submission_failure(symbol, p, result, sent)
                if isinstance(result, DemoError) and result.kind in (
                    "permission",
                    "authentication",
                    "account",
                    "environment",
                    "redirect",
                    "ip",
                    "clock",
                ):
                    fatal = result
                continue
            self._source(result)
            self._submission_ack(symbol, p, result, accepted(result, key), sent)
        if fatal:
            raise fatal
        self._stage = "protect"

    def _close_leg(self, symbol, account, holding, reason):
        if self._state["book"][symbol].get("residualExit"):
            # 新编号仅可用于已证实的剩余量。在写新意图之前再次核对独立账户快照。
            fresh = portfolio.scoped(self._read_account(), symbol)
            fresh.confirmed(symbol, number(holding["net"], signed=True))
            if fresh.orders or fresh.positions[symbol].average != account.positions[symbol].average:
                raise Rejected(portfolio.UNVERIFIED)
            if holding["clOrdId"] in self._original_legs and not fresh.covered(
                holding, self._now()
            ):
                raise Rejected(portfolio.UNVERIFIED)
            account = fresh
        now = self._now()
        pos = account.positions[symbol]
        close = intent(
            reduce_only(holding, account, now),
            holding["decisionId"],
            pos.mark,
            self._journal.session_id,
        )
        close.update(threeExit=True, exitAt=holding["exitAt"])
        if getattr(self._fifteen, "bounded", None):
            # 风险减仓可能发生在 poll 刚提交原账本之后。下一次签发必须等终态对账。
            self._fifteen.market.suspend_journal()
        self._submit(
            close,
            {
                "kind": "risk",
                "reason": reason,
                "instId": symbol,
                "decisionId": holding["decisionId"],
            },
            exitBlocked=True,
            **(
                {"cooldown": self.timeline_ms() + three.BAR}
                if self._state.get("reviewSha256") in exploration.REVIEWS
                and self._state.get("reviewSha256") != exploration.DYNAMIC_REVIEW
                else {}
            ),
            quantity=close["body"]["sz"],
            filled="0",
        )

    def tick(self) -> dict:
        with self._lock:
            if not self._binding:
                return self.snapshot()
            try:
                self._stage = "control"
                check_environment()
                self._journal.check()
                self._stage = "receipt"
                if self._view.get("threeMinute"):
                    return self._portfolio_tick()
                pending = self._state["pending"]
                evidence = self._lookup(pending) if pending else None
                account = self._read_account()
                if pending and evidence:
                    self._settle(pending, evidence, account)
                self._account(account)
                if self._state.get("finishing"):
                    if self._state["holding"] and not self._state["pending"]:
                        self._monitor(account)
                    return self._finish_flat(account)
                if (
                    not self._binding.executor
                    and not self._state["pending"]
                    and not self._state["holding"]
                    and not account.flat()
                    and self._view["state"] != "observing"
                ):
                    self._block("专户存在未认领持仓、挂单或策略单。持续核对，不接管或撤销。")
                elif pending and not evidence:
                    self._block(UNRESOLVED)
                elif self._state["pending"]:
                    if self._view["state"] == "recovering":
                        self._block(UNRESOLVED)
                elif self._state["holding"]:
                    self._monitor(account)
                elif self._active.is_set():
                    if self._binding.executor is None:
                        if self._view["model"] is None:
                            return self.snapshot()
                        if not self._view["decisions"]:
                            self._decide(account)
                        elif not self._binding.fixture and self.timeline_ms() >= self._labels_after:
                            # 只在无执行权限、无在途任务时回补公开标签，避免延误保护核验。
                            self._labels_after = self.timeline_ms() + 300_000
                            mature_labels(self._conn)
                    elif not account.flat():
                        self._block("模拟专户存在未认领的持仓、挂单或策略单，已暂停新增")
                    else:
                        if self._view["state"] == "recovering":
                            self._status("running", "对账通过，模拟会话已启动")
                        if not pending:
                            if self._binding.experiment:
                                self._experiment_step(account)
                            else:
                                self._decide(account)
                if self._binding and self._binding.experiment:
                    self._assess(account)
            except (psycopg.Error, LostControl) as exc:
                row = fault.details(
                    exc, self._stage, self.timeline_ms(), pending=self._view["pending"]
                )
                self._deferred_fault = (self._journal.session_id, row)
                self.request_pause()
                self._view = {
                    **self._view,
                    "state": "blocked",
                    "verified": False,
                    "reason": fault.message(row),
                    "fault": row,
                }
                self._release()
                error = Rejected("模拟会话失去数据库连接或执行权，已停止执行")
                error.session_fault = row
                raise error from None
            except (*INVALID_DATA, RuntimeError) as exc:
                if self._hold_read(exc):
                    return self.snapshot()
                self._recovery = None
                retry = (
                    self._rechecks is not None
                    or (self._state.get("finishing") and self._view["verified"])
                    or (
                        self._view["verified"]
                        and self._view.get("account") is not None
                        and self._view["state"] in ("running", "observing", "paused")
                    )
                )
                self.request_pause()
                self._view = {
                    **self._view,
                    "verified": False,
                    "account": None,
                    "pnl": None,
                    "portfolio": None,
                }
                row = self._fault(
                    exc, self._stage, pending=bool(self._state["pending"]), blocking=True
                )
                self._rechecks = (
                    0
                    if (
                        retry
                        and (self._flat_before() or self._state.get("finishing"))
                        and self._stage in ("account", "recheck")
                        and self._retryable_read(exc)
                        and (not row["faultPending"] or self._state.get("finishing"))
                        and row["faultEndpoint"]
                        in ("TIME", "CONFIG", "BALANCE", "POSITIONS", "ORDERS", "ALGOS")
                    )
                    else None
                )
                reason = fault.message(row)
                self._block(
                    reason
                    + (
                        "。仅复核读取，执行已暂停。"
                        if self._rechecks is not None
                        else "。已阻断，请手动复核。"
                    )
                )
            return self.snapshot()

    def request_pause(self):
        """不等待行情或提交前的远端核验，在暂停按钮回调中立即调用。"""
        self._active.clear()
        if self._fifteen:
            self._fifteen.close()
        self._plan = None
        binding = self._binding
        if binding:
            binding.api.pause()

    def pause(self) -> dict:
        self.request_pause()
        with self._lock:
            if self._recovery:
                self._recovery = None
                if self._flat_before() or self._state.get("finishing"):
                    self._rechecks = 0
            if self._fast_finish:
                self._fast_finish = False
                if self._state.get("book"):
                    self._closing.clear()
            if self._binding:
                self._binding.api.pause()
                self._interrupt_scan()
                self._status("paused", PAUSED)
            return self.snapshot()

    def end(self, *, confirmed: bool = False) -> dict:
        if confirmed is not True:
            raise Rejected("须确认结束模拟会话")
        self.request_pause()
        with self._lock:
            if self._binding:
                self._binding.api.pause()
                if (
                    self._outstanding()
                    or self._view["pending"]
                    or self._view["hasPosition"]
                    or not self._view["verified"]
                ):
                    self._status("paused", PAUSED)
                    raise Rejected("尚有待核实委托或余仓，已暂停新增，不能结案")
                if self._state.get("fifteen"):
                    fifteen.finish_labels(self)
                message = "模拟会话已结束"
                if self._fast_finish:
                    elapsed = max(0, self.timeline_ms() - self._state["finishStartedAt"])
                    message += f" · 收尾用时 {elapsed / 1000:.2f} 秒，空仓与委托已核清。"
                self._status("ended", message)
                if self._fast_finish:
                    # 只在安全结案写入成功后冻结最终用时。后续刷新不再累计。
                    self._view.update(
                        finishElapsedMs=elapsed,
                        finishCount=self._state["finishCount"],
                        finishRemaining=[],
                        finishIsolated=[],
                        finishStep="completed",
                    )
                self._release()
                self._view["verified"] = False
            return self.snapshot()

    def _release(self):
        if self._fifteen and self._view.get("pairManifest"):
            self._fifteen.close()
        if self._research is not None:
            self._research.close()
            self._research = None
        self._recovery = None
        self._active.clear()
        self._plan = None
        self._scan = None
        self._last_scan.clear()
        self._entry_proofs.clear()
        self._binding = self._journal = None
        self._fixture_offset = 0
        self._stack.close()
        self._model_locked = False
        self._research_model = None

    def close(self):
        self.request_pause()
        with self._lock:
            try:
                if not self._state.get("finishing"):
                    self.pause()
            finally:
                self._release()
                self._keys = None
