"""仅供本机控制服务调用的同步会话。每个实例使用一个专用的自动提交连接。

控制层在后台串行调用 start(confirmed=True)、tick()、pause()、end(confirmed=True)，
停止后台时总是 close()。snapshot() 只复制内存状态，绝不触发钥匙串或网络访问。
当前发布的 ProvMO 0.1 只展示历史研究输出，不能激活适配器的交易权限。
"""

import hashlib
from collections.abc import Callable
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event, RLock
from uuid import uuid4

import psycopg

from . import demo_session_a13 as a13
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
from .demo_session_receipts import accepted, receipt
from .demo_session_signal import MODEL, RESEARCH_ONLY, Decision, research_decision
from .market import DAY, HOUR
from .models import Side
from .okx.wire import DemoKeys, Rejected, check_environment, check_symbol, now_ms, number, timestamp
from .risk.portfolio import Denied
from .settings import data_home
from .updates.payload import PIN

INVALID_DATA = (Rejected, ValueError, TypeError, KeyError, AttributeError, ArithmeticError, OSError)
UNRESOLVED = "委托结果待核实，保留原编号。仅查询委托、成交和持仓，禁止重发。"
ACCOUNT_ERROR = "模拟专户或回执核对未通过，已暂停。请检查账户、网络及委托状态。"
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

    def __post_init__(self):
        # 当前包没有模拟授权。隔离测试也必须由同一适配器处理查询和委托。
        if self.executor is not None and (not self.fixture or self.executor is not self.api):
            raise Rejected("模型用途与执行通道不匹配")

    @property
    def source(self):
        return "fixture" if self.fixture else "okx_demo"

    def validate(self, proof):
        if (
            proof.get("environment") != "demo"
            or proof.get("source") != self.source
            or proof.get("verified") is not True
            or proof.get("trade_permission") is not True
            or type(proof.get("at_ms")) is not int
            or abs(proof["at_ms"] - now_ms()) >= 30_000
        ):
            raise Rejected("模拟盘来源、身份、时钟或权限不符")


def _bind(stack: ExitStack, keys: DemoKeys | None, home: Path) -> _Binding:
    # 不接受来自用户请求的 URL、模拟标记、适配器、策略、脚本或模型文件。
    from . import demo_vault
    from .okx.demo import DemoAPI

    keys = keys if keys is not None else demo_vault.load()
    api = stack.enter_context(DemoAPI(keys))
    identity = hashlib.sha256(("AutoSali/okx_demo/" + keys.uid).encode("ascii")).hexdigest()
    return _Binding(api, identity, lambda: research_decision(home))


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
    }


class DemoSession:
    def __init__(self, conn, keys: DemoKeys | None = None, *, home: Path | None = None):
        self._conn = conn
        self._keys = keys
        self._home = home
        self._stack = ExitStack()
        self._lock = RLock()
        self._active = Event()
        self._binding = None
        self._journal = None
        self._view = _empty()
        self._state = {}
        self._offset = 0
        self._labels_after = 0

    def snapshot(self) -> dict:
        view = deepcopy(self._view)
        # 观察日志保留精确阶段，Mac 状态机只接受约定的控制状态。
        view["state"] = {"research_only": "blocked", "recovering": "starting"}.get(
            view["state"], view["state"]
        )
        view["canStart"] = view["verified"] and view["state"] in ("paused", "ended")
        return view

    def _now(self):
        return now_ms() + self._offset

    def _save(self, *events: dict, **changes):
        checkpoint = {**self._state, **changes}
        at = now_ms()
        records = []
        for data in events:
            item = dict(data)
            if self._binding.fixture:
                item["source"] = "fixture"
            item.setdefault("source", "local")
            if item["kind"] == "decision":
                item["predictionKind"] = a13.timing(item, at)
            if item["kind"] in ("decision", "order", "fill"):
                item["a13"] = a13.check(item, at)
            records.append(item)
        self._journal.record(at, checkpoint, *records)
        self._state = checkpoint
        view = {
            **self._view,
            "observedAt": at,
            "pending": bool(checkpoint["pending"]),
            "hasPosition": bool(
                checkpoint["holding"] or (self._view["account"] or {}).get("positions")
            ),
        }
        for event in records:
            item = dict(event, at=at)
            kind = item["kind"]
            if kind == "session":
                view.update(state=item["state"], reason=item["reason"])
            elif kind == "account":
                view.update(account=item, lastAccountAt=at, hasPosition=bool(item["positions"]))
                view["pnl"] = {k: item.get(k) for k in ("upl", "realizedPnl", "fees", "fundingFee")}
            elif kind in ("decision", "order", "fill"):
                view[kind + "s"] = [item, *view[kind + "s"]][:20]
        self._view = view

    def _status(self, state, reason, *events):
        event = {"kind": "session", "state": state, "reason": reason, "model": self._view["model"]}
        self._save(*events, event)

    def _block(self, reason):
        self._active.clear()
        self._binding.api.pause()
        if self._view["state"] == "blocked" and self._view["reason"] == reason:
            return
        self._view = {**self._view, "state": "blocked", "reason": reason}
        self._status("blocked", reason, {"kind": "error", "reason": reason})

    def start(self, *, confirmed: bool = False, model: str = MODEL) -> dict:
        if confirmed is not True or model != MODEL:
            raise Rejected("须在本机确认模拟会话和模型")
        with self._lock:
            check_environment()
            if self._active.is_set():
                raise Rejected("模拟会话已启动")
            self._release()
            self._view = _empty()
            self._active.set()
            try:
                binding = self._binding = _bind(self._stack, self._keys, self._home or data_home())
                # 适配器决定传输来源。模拟服务联测从第一条事件起就必须标成夹具。
                proof = binding.api.verify()
                if proof.get("source") == "fixture" and not binding.fixture:
                    binding = self._binding = replace(binding, fixture=True)
                binding.validate(proof)
                self._journal = Journal(self._conn, binding.account, fixture=binding.fixture)
                previous = self._journal.acquire()
                self._stack.callback(self._journal.release)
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
                self._view = {
                    **self._view,
                    "model": None if binding.executor else model,
                    "configured": True,
                    "sessionId": self._journal.session_id,
                }
                self._status("recovering", "正在核对模拟专户与上次会话的未决委托")
                # 0.1 的研究清单无模拟委托权限。只有隔离的测试替身领取测试执行权。
                if self._active.is_set() and binding.executor:
                    proof = binding.executor.start()
                    binding.validate(proof)
                if not self._active.is_set():
                    return self.pause()
                self._offset = proof["at_ms"] - now_ms()
                self._view = {
                    **self._view,
                    "source": binding.source,
                    "verified": True,
                    "verifiedAt": proof["at_ms"],
                }
                return self.tick()
            except Exception:  # noqa: BLE001  启动失败须释放所有资源且不能回传外部异常。
                self._view = {**self._view, "state": "blocked", "reason": ACCOUNT_ERROR}
                self._release()
                raise Rejected("无法启动，请核实独占会话、模拟专户及本机配置") from None

    def _account(self, account: Account):
        current = account.view()
        if self._state["holding"]:
            covered = account.covered(self._state["holding"], self._now())
            protection = {"verified": covered, "at": self._now()}
        else:
            protection = None
        self._view = {**self._view, "protection": protection}
        self._save({"kind": "account", "source": self._binding.source, **current})

    def _check(self):
        check_environment()
        self._journal.check()
        if not self._active.is_set() or self._binding.executor is None:
            raise Rejected("当前会话未取得执行权限")

    def _submit(self, pending, *events, quote_ms=None, **changes):
        self._check()
        self._save(*events, order_event(pending, "intent"), pending=pending, **changes)
        # 独立提交后才允许写请求。即使进程在此退出，恢复也只能查原单。
        if not self._active.is_set() or (
            quote_ms is not None and not 0 <= self._now() - quote_ms < QUOTE_MS
        ):
            self._save(order_event(pending, "rejected"), pending=None)
            self._block("暂停或报价已过期，未发送本次委托")
            return
        self._check()
        try:
            row = self._binding.executor.place(deepcopy(pending["body"]))
            self._source(row)
            oid = accepted(row, pending["body"]["clOrdId"])
        except Exception as error:  # noqa: BLE001  发出后未经核实的异常一律按未知处理。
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
                self._save(order_event(pending, "rejected"), pending=None)
                self._block("模拟委托被拒，保留意图并暂停。不会再次提交该信号。")
            else:
                self._save(order_event(pending, "unknown"))
                self._block(UNRESOLVED)
            return
        updated = {**pending, "ordId": oid, "state": "accepted"}
        if row.get("ts"):
            updated["updatedAt"] = timestamp(row["ts"])
        self._save(order_event(updated, "accepted", remote=True), pending=updated)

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
            # 即使暂时查不到委托也核查成交，但不凭空列表或持仓推断终态。
            api.fills(order.symbol, order.exchange_id or None)
            return None
        self._source(detail)
        fills = api.fills(order.symbol, detail["ordId"])
        for trade in fills:
            self._source(trade)
        return receipt(order, detail, fills, self._now(), number(pending["accFillSz"]))

    def _settle(self, pending, evidence, account):
        updated, holding, events = reconcile(
            pending, evidence, account, self._state["holding"], self._binding.source
        )
        if events:
            self._save(*events, pending=updated, holding=holding)
        if updated is None:
            if pending["body"]["reduceOnly"] and holding:
                self._block("只减仓未全部成交，保留余仓和告警，须人工核查。")
            elif self._view["state"] == "blocked":
                self._status("paused", "原委托已核对，确认后方可重新启动。")
            return
        if (
            self._active.is_set()
            and self._binding.executor is not None
            and updated["sessionId"] == self._journal.session_id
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

    def _monitor(self, account):
        holding = self._state["holding"]
        symbol = check_symbol(holding["instId"])
        net = number(holding["net"], signed=True)
        account.confirmed(symbol, net)
        if account.orders:
            raise Rejected("存在未核实普通委托")
        covered = account.covered(holding, self._now())
        mark = account.positions[symbol].mark
        stopped = net * (mark - number(holding["normal"], positive=True)) <= 0
        if covered and not stopped:
            if self._view["state"] == "recovering":
                self._status("running", "上次会话余仓与保护已核实，继续监测")
            return
        reason = "已触及服务端保护价，优先只减仓退出" if stopped else PROTECTION_ERROR
        if (
            self._state["exitBlocked"]
            or not self._active.is_set()
            or self._binding.executor is None
        ):
            self._block("当前余仓需人工核实保护和退出状态，暂停新增。")
            return
        order = reduce_only(holding, account, self._now())
        self._submit(
            intent(order, holding["decisionId"], mark, self._journal.session_id),
            {"kind": "risk", "reason": reason},
            exitBlocked=True,
        )

    def _decide(self, account):
        try:
            decision = self._binding.decision()
        except (*INVALID_DATA, StopIteration, RuntimeError):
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

    def tick(self) -> dict:
        with self._lock:
            if not self._binding or not (
                self._active.is_set() or self._state["pending"] or self._state["holding"]
            ):
                return self.snapshot()
            try:
                check_environment()
                self._journal.check()
                pending = self._state["pending"]
                evidence = self._lookup(pending) if pending else None
                account = Account.read(self._binding.api, self._now, self._binding.source)
                if pending and evidence:
                    self._settle(pending, evidence, account)
                self._account(account)
                if pending and not evidence:
                    self._block(UNRESOLVED)
                elif self._state["pending"]:
                    if self._view["state"] == "recovering":
                        self._block(UNRESOLVED)
                elif self._state["holding"]:
                    self._monitor(account)
                elif self._active.is_set():
                    if self._binding.executor is None:
                        if not self._view["decisions"]:
                            self._decide(account)
                        elif not self._binding.fixture and now_ms() >= self._labels_after:
                            # 只在无执行权限、无在途任务时回补公开标签，避免延误保护核验。
                            self._labels_after = now_ms() + 300_000
                            mature_labels(self._conn)
                    elif not account.flat():
                        self._block("模拟专户存在未认领的持仓、挂单或策略单，已暂停新增")
                    else:
                        if self._view["state"] == "recovering":
                            self._status("running", "对账通过，模拟会话已启动")
                        if not pending:
                            self._decide(account)
            except (psycopg.Error, LostControl):
                self.request_pause()
                self._view = {
                    **self._view,
                    "state": "blocked",
                    "verified": False,
                    "reason": ACCOUNT_ERROR,
                }
                self._release()
                raise Rejected("模拟会话失去数据库连接或执行权，已停止执行") from None
            except (*INVALID_DATA, RuntimeError):
                reason = UNRESOLVED if self._state["pending"] else ACCOUNT_ERROR
                self._block(reason)
            return self.snapshot()

    def request_pause(self):
        """不等待行情或提交前的远端核验，在暂停按钮回调中立即调用。"""
        self._active.clear()
        binding = self._binding
        if binding:
            binding.api.pause()

    def pause(self) -> dict:
        self.request_pause()
        with self._lock:
            if self._binding:
                self._binding.api.pause()
                self._status("paused", PAUSED)
            return self.snapshot()

    def end(self, *, confirmed: bool = False) -> dict:
        if confirmed is not True:
            raise Rejected("须确认结束模拟会话")
        self.request_pause()
        with self._lock:
            if self._binding:
                self._binding.api.pause()
                if self._state["pending"] or self._state["holding"]:
                    self._status("paused", PAUSED)
                    raise Rejected("尚有待核实委托或余仓，已暂停新增，不能结案")
                self._status("ended", "模拟会话已结束")
                self._release()
            return self.snapshot()

    def _release(self):
        self._active.clear()
        self._binding = self._journal = None
        self._offset = 0
        self._stack.close()

    def close(self):
        self.request_pause()
        with self._lock:
            try:
                self.pause()
            finally:
                self._release()
                self._keys = None
