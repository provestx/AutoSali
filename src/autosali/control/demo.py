"""托管的本机后台专用。所有网络和钥匙串操作在同一个串行工作循环中运行。"""

import asyncio
import re
from threading import Event
from uuid import uuid4

from psycopg.types.json import Jsonb

from autosali import demo_fault, demo_fifteen, demo_three, demo_three_strategy, demo_vault
from autosali.demo_experiment import CONTRACT
from autosali.demo_experiment_risk import TARGETS
from autosali.demo_session import MODEL, MODEL_ERROR, RESEARCH_ONLY, DemoSession
from autosali.demo_session_journal import CHECKPOINT
from autosali.okx.account import ACCOUNT_CHECKS
from autosali.okx.demo import DemoError
from autosali.okx.wire import DemoKeys, DemoLookup, Rejected, check_environment, now_ms

# 没有传入交易参数、站点、路径、任意模型或夹具开关的命令。
SHAPES = {
    "demoConfigure": {"uid", "key", "secret", "passphrase", "confirmed"},
    "demoVerify": set(),
    "demoRecover": {"confirmed"},
    "demoRetire": {"confirmed"},
    "demoFifteen": {"model", "confirmed", "contract", "modelDigest"},
    "demoPair": {"version", "manifest", "seats", "confirmed"},
    "demoThree": {"model", "confirmed", "contract"},
    "demoExperiment": {"model", "confirmed", "contract"},
    "demoStart": {"model", "confirmed"},
    "demoMonitor": {"confirmed"},
    "demoEnd": {"confirmed"},
    "demoDelete": {"confirmed"},
    "demoPause": set(),
}
CREDENTIALS = ("uid", "key", "secret", "passphrase")
PERIOD = 5
STALE = 20_000
MARKER = "demo_configured"


def _refuse():
    raise DemoError("conflict", "会话已变化，请重新核对")


def _pending(conn):
    """逐专户只认最新检查点。夹具、演练和只读专户均不能成为恢复来源。"""
    rows = conn.execute(
        """SELECT DISTINCT ON (payload->>'account') payload FROM snapshots
           WHERE category=%s AND payload->'fixture'='false'::jsonb
           ORDER BY payload->>'account', id DESC""",
        (CHECKPOINT,),
    )
    previous = None
    for (row,) in rows:
        state = row["state"]
        if row.get("version") != 1 or not re.fullmatch("[a-f0-9]{64}", row["account"]):
            _refuse()
        if any(
            state.get(k)
            for k in ("book", "pending", "holding", "openOrders", "hasPosition", "finishing")
        ):
            if previous is not None:
                _refuse()
            previous = row
    return previous


def _resting(conn):
    # 仅读本机存在标记，启动窗口、公开行情、读取快照均不主动打开钥匙串。
    marker = conn.execute(
        "SELECT payload FROM snapshots WHERE category=%s ORDER BY id DESC LIMIT 1", (MARKER,)
    ).fetchone()
    previous = _pending(conn)
    state = previous["state"] if previous else {}
    return {
        "source": "local",
        "configured": bool(previous or (marker and marker[0].get("configured") is True)),
        "state": "blocked" if previous else "idle",
        "verified": False,
        "canStart": False,
        "pending": bool(state.get("pending") or state.get("openOrders")),
        "hasPosition": bool(state.get("holding") or state.get("hasPosition")),
        "finishing": bool(state.get("finishing")),
        "sessionId": previous.get("sessionId") if previous else None,
        "observedAt": now_ms(),
    }


def _error(exc):
    # 任何第三方异常的正文、响应及请求都不能进入界面或日志。
    if isinstance(exc, DemoError):
        code = (
            exc.code if isinstance(exc.code, str) and re.fullmatch(r"[0-9]{5}", exc.code) else None
        )
        if exc.kind in ("account", "balance") and exc.diagnostic in ACCOUNT_CHECKS:
            return {"kind": exc.diagnostic, "code": None}
        known = {
            "keychain",
            "missing",
            "environment",
            "clock",
            "ip",
            "authentication",
            "permission",
            "account",
            "balance",
            "network",
            "timeout",
            "rate_limit",
            "three_model",
            "model",
            "conflict",
        }
        return {"kind": exc.kind if exc.kind in known else "unknown", "code": code}
    if isinstance(exc, Rejected):
        codes = {
            "配对操作与本场确认的模型、策略、席位或模拟专户不符": "intent_changed",
            "模型版本已变化": "intent_changed",
            "请先安装 ProvMO 和运行组件": "pair_missing",
            "当前模拟清单已撤销该版本、提交或原件": "pair_unavailable",
            "模型或策略不覆盖下一目标，不能启动": "intent_expired",
            "模型与策略无共同有效期": "intent_expired",
            "模拟部署权重尚未冻结或已过期，请在更新中心核对。原仓保护与退出保持有效。": "intent_expired",
            "策略与模型周期不匹配": "intent_period",
            "席位超过签名模型声明的范围": "intent_seats",
            "席位超出签名策略或宿主上限": "intent_seats",
            "请先安装并选择意图策略": "intent_changed",
            "原场次不得切换策略或席位": "intent_changed",
            "原场次不得切换部署模型": "intent_changed",
            "策略版本或摘要已变化，请重新检查并确认": "intent_changed",
            "组件目录回退、版本被替换或确认已过期，请重新检查": "intent_changed",
        }
        if str(exc) in codes:
            return {"kind": codes[str(exc)]}
    return {"kind": "unknown"}


class DemoController:
    """事件循环只读已完成的状态。专用自动提交连接不得与管理服务或查询共享。"""

    def __init__(self, conn, home):
        self.conn = conn
        from ..resident import Resident

        self.session = DemoSession(conn, home=home)
        self.view = _resting(conn)
        self.resident = Resident(home)
        self.revision = uuid4().hex
        self.pending = None
        self.busy = None
        self.connected = False
        self.cancelled = Event()
        self.closed = False
        self.wake = asyncio.Event()
        self.task = asyncio.create_task(self._run())

    @staticmethod
    def _official(view):
        return view.get("source") == "okx_demo"

    def can_restart(self):
        """同一事件循环内检查，再由管理端同步禁止新操作。"""
        if self.closed or self.pending or self.busy:
            return False
        view = self.view
        return (
            view.get("state") in ("idle", "ended")
            and not any(
                view.get(k) for k in ("pending", "hasPosition", "finishing", "reviewRequired")
            )
            and _pending(self.conn) is None
        )

    def require_strategy_selection(self):
        """仅允许切换下一场的策略。监测专户仍禁止重启或更新后台。"""
        if self.closed or self.busy or self.pending or self.task.done():
            raise Rejected("后台正在处理请求或已关闭，请稍后再试")
        if self.view.get("state") in ("idle", "ended"):
            if not self.can_restart():
                raise Rejected("有未决回执或未清记录，请先核对")
            return
        view = self.snapshot()
        if view.get("finishing") or view.get("resumeExits") or view.get("reviewRequired"):
            raise Rejected("场次正在收尾或等待复核，请先完成核对")
        if (
            view.get("state") != "paused"
            or view.get("startedAt", False) is not None
            or any(
                view.get(k)
                for k in (
                    "model",
                    "experiment",
                    "threeMinute",
                    "pairVersion",
                    "decisions",
                    "orders",
                    "fills",
                )
            )
        ):
            raise Rejected("当前场次已启动或尚未结束，请结束后再切换策略")
        account = view.get("account")
        if not (
            self.connected
            and self._official(view)
            and view.get("sessionId")
            and view.get("verified") is True
            and view.get("lastAccountAt")
            and view.get("orderAccess") is False
            and isinstance(account, dict)
            and not view.get("canRecover")
            and view.get("recoveryChecks") is None
        ):
            raise Rejected("专户状态未核实或已过期，请重新验证模拟账户")
        if view.get("hasPosition") is not False or account.get("positions") != []:
            raise Rejected("尚未确认空仓，请核对专户持仓")
        if account.get("openOrders") != 0 or account.get("stops") != 0:
            raise Rejected("尚未确认无挂单和保护单，请核对专户委托")
        if (
            view.get("pending") is not False
            or view.get("inFlightCount") != 0
            or view.get("unknownCount") != 0
            or _pending(self.conn) is not None
        ):
            raise Rejected("有未决回执或未清记录，请先核对")
        if (
            not view.get("canObserve")
            or not view.get("canFifteen")
            or view.get("finishing") is not False
        ):
            raise Rejected("未确认仅在监测专户，请核对模拟会话状态")

    def snapshot(self):
        view = dict(self.view, revision=self.revision, environment="demo", orderAccess=False)
        if getattr(self, "resident", None) and self.resident.status:
            view["resident"] = self.resident.status
        # 首页只需最近的状态和信号。完整记录由 demoObserve 游标逐页返回。
        for key in ("decisions", "orders", "fills"):
            if view.get(key):
                view[key] = view[key][:2]
        stamp = view.get("lastAccountAt")
        if (
            view.get("recoveryChecks") is None
            and stamp
            and view["state"] != "ended"
            and not 0 <= self.session.timeline_ms() - stamp < STALE
        ):
            view.update(
                verified=False,
                canStart=False,
                account=None,
                pnl=None,
                protection=None,
                kind="timeout",
            )
        if view.get("reason") == MODEL_ERROR:
            view.update(kind="model", canStart=False)
        if view.get("reason") == RESEARCH_ONLY and view["state"] == "blocked":
            view["state"] = "research_only"
        if self.busy:
            view.update(state=self.busy, canStart=False)
        if view.get("source") != "okx_demo" or self.busy or not view["verified"]:
            view["canStart"] = False
            view["canObserve"] = False
        if not view["verified"] or view["state"] == "ended":
            view.update(
                account=None,
                pnl=None,
                protection=None,
                canStart=False,
                change=None,
                bills=None,
                series=[],
                baseline=None,
                portfolio=None,
                resumeExits=False,
            )
        if (
            not self._official(view)
            or self.busy
            or not view["verified"]
            or (
                view["state"] != "paused"
                and not (view["state"] == "finishing" and view.get("resumeExits"))
            )
        ):
            view["canExperiment"] = False
            view["canThree"] = False
            view["canFifteen"] = False
        return view

    def accept(self, req):
        op = req["op"]
        check_environment()
        if self.closed or self.task.done() or op not in SHAPES:
            _refuse()
        fields = SHAPES[op]
        required = fields | {"op"}
        public_input = "featureSha256" in req
        if public_input:
            if op != "demoThree" or req["featureSha256"] != demo_three.PUBLIC:
                _refuse()
            required.add("featureSha256")
        rolling = "reviewSha256" in req
        if rolling:
            allowed = {
                "demoThree": demo_three_strategy.REVIEWS,
                "demoFifteen": demo_fifteen.REVIEWS,
            }
            if req["reviewSha256"] not in allowed.get(op, ()):
                _refuse()
            required.add("reviewSha256")
        target = req.get("notionalPercent", 0)
        if "fullBudget" in req:
            if (
                op not in ("demoThree", "demoFifteen")
                or req["fullBudget"] is not True
                or "notionalPercent" in req
                or req.get("sizingSha256") != demo_three_strategy.CASH
            ):
                _refuse()
            target = demo_three_strategy.FULL
            required.update(("fullBudget", "sizingSha256"))
        elif op in ("demoThree", "demoFifteen") and "notionalPercent" in req:
            if type(target) is not int or target not in TARGETS:
                _refuse()
            if not target or req.get("sizingSha256") != demo_three_strategy.SIZING:
                _refuse()
            required.update(("notionalPercent", "sizingSha256"))
        catalog = op == "demoThree" and req.get("contract") in demo_three_strategy.CATALOGS
        identity = {"strategyId", "strategyVersion", "strategySha256"}
        multi = catalog and req["contract"] != demo_three_strategy.CATALOG
        if multi:
            limit = req.get("strategyLimit")
            versions = {
                demo_three_strategy.MULTI: ("2.0.0",),
                demo_three_strategy.FIVE: ("3.0.0", "0.3.0"),
                demo_three_strategy.EXITS: ("4.0.0", "0.4.0"),
            }
            five = req["contract"] != demo_three_strategy.MULTI
            parameters = req["contract"] == demo_three_strategy.PARAMETERS
            if parameters:
                from autosali.strategies.contract import semver
                from autosali.strategies.parameters import SCHEMA

                if req.get("strategyProtocol") != SCHEMA:
                    _refuse()
                semver(req.get("strategyVersion"))
                identity.add("strategyProtocol")
            if (
                (not parameters and req.get("strategyVersion") not in versions[req["contract"]])
                or type(limit) is not int
                or not 1 <= limit <= (5 if five else 3)
            ):
                _refuse()
            required.add("strategyLimit")
        if op == "demoFifteen" and not self.snapshot().get("resumeExits"):
            required |= {"strategySha256", "strategyLimit"}
        if catalog:
            required |= identity
        if op != "demoPause":
            required.add("revision")
            if req.get("revision") != self.revision:
                _refuse()
        if "moduleChoice" in req:
            from autosali.strategies.modules import valid_choice
            if op!="demoPair" or not valid_choice(req["moduleChoice"]):
                _refuse()
            required.add("moduleChoice")
        if "historical" in req:
            if (
                op != "demoPair"
                or req["historical"] is not True
                or self.snapshot().get("startedAt")
            ):
                _refuse()
            required.add("historical")
        immediate = "finishNow" in req
        if immediate:
            if req["finishNow"] is not True or op not in (
                "demoEnd",
                "demoThree",
                "demoFifteen",
                "demoPair",
            ):
                _refuse()
            required.add("finishNow")
        if set(req) != required or ("confirmed" in fields and req["confirmed"] is not True):
            _refuse()
        view = self.snapshot()
        if immediate and (
            not view.get("threeMinute")
            or (op in ("demoThree", "demoFifteen", "demoPair") and not view.get("resumeExits"))
        ):
            _refuse()
        if op == "demoPause":
            if (
                not self.connected
                or self.busy not in (None, "starting")
                or (view["finishing"] and not view.get("finishImmediate"))
            ):
                _refuse()
            self.cancelled.set()
            self.session.request_pause()
        elif self.busy:
            _refuse()
        if op in ("demoConfigure", "demoDelete"):
            if self.connected or view["pending"] or view["hasPosition"] or view["finishing"]:
                _refuse()
            if op == "demoDelete" and not view["configured"]:
                _refuse()
        if op == "demoRetire" and (
            not self.connected
            or not self._official(view)
            or not view.get("canRetire")
            or not view["verified"]
            or view["state"] != "finishing"
            or view.get("orderAccess") is not False
        ):
            _refuse()
        if op == "demoRecover" and (
            not self.connected
            or not self._official(view)
            or not view.get("canRecover")
            or view.get("reviewRequired")
            or view["verified"]
            or view.get("threeMinute") is not True
            or view.get("orderAccess") is not False
            or view["state"] not in ("blocked", "finishing")
        ):
            _refuse()
        if op == "demoVerify" and (
            view.get("recoveryChecks") is not None
            or view.get("canRecover")
            or view["state"] in ("running", "observing", "research_only")
            or (view["finishing"] and view["verified"])
        ):
            _refuse()
        if op == "demoMonitor" and (
            not self.connected or not view.get("canObserve") or view["source"] != "okx_demo"
        ):
            _refuse()
        if op == "demoStart" and (
            req.get("model") != MODEL
            or not self.connected
            or not view["canStart"]
            or view["source"] != "okx_demo"
            or view["pending"]
            or view["hasPosition"]
        ):
            _refuse()
        if op == "demoPair":
            version, manifest, seats = req["version"], req["manifest"], req["seats"]
            resume = bool(view.get("resumeExits"))
            if (
                not self.connected
                or not self._official(view)
                or view.get("orderAccess") is not False
                or not view.get("canFifteen")
                or not view.get("verified")
                or type(version) is not str
                or not re.fullmatch(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}", version)
                or type(manifest) is not str
                or not re.fullmatch("[a-f0-9]{64}", manifest)
                or type(seats) is not int
                or not (1 if req.get("moduleChoice") else 2) <= seats <= 5
                or resume != immediate
                or (not resume and (view["pending"] or view["hasPosition"] or view["finishing"]))
                or (
                    (view.get("startedAt") or resume)
                    and (
                        view.get("pairVersion") != version
                        or view.get("pairManifest") != manifest
                        or view.get("moduleChoice")!=req.get("moduleChoice")
                        or view.get("fifteenDigest") != manifest
                        or (view.get("intentPolicy") or {}).get("limit") != seats
                    )
                )
            ):
                _refuse()
        if op == "demoFifteen" and (
            view.get("pairManifest") is not None
            or view.get("pairVersion") is not None
            or (view.get("resumeExits") and (target or rolling))
            or (target and not rolling)
            or (
                view.get("startedAt")
                and not view.get("resumeExits")
                and (
                    req.get("reviewSha256") != view.get("reviewSha256")
                    or target != demo_three_strategy.target_of(view)
                    or req.get("strategySha256") != (view.get("intentPolicy") or {}).get("digest")
                    or req.get("strategyLimit") != (view.get("intentPolicy") or {}).get("limit")
                )
            )
            or (
                not view.get("resumeExits")
                and (
                    not isinstance(req.get("strategySha256"), str)
                    or not re.fullmatch("[a-f0-9]{64}", req["strategySha256"])
                    or type(req.get("strategyLimit")) is not int
                    or not 1 <= req["strategyLimit"] <= 5
                )
            )
            or req["model"] != demo_fifteen.MODEL
            or req["contract"] != demo_fifteen.CONTRACT
            or not isinstance(req["modelDigest"], str)
            or not re.fullmatch("[a-f0-9]{64}", req["modelDigest"])
            or (view.get("startedAt") and view.get("fifteenDigest") != req["modelDigest"])
            or not self.connected
            or not self._official(view)
            or not view.get("canFifteen")
            or ((view["pending"] or view["hasPosition"]) and not view.get("resumeExits"))
            or view["orderAccess"] is not False
        ):
            _refuse()
        if op == "demoThree" and (
            (view.get("resumeExits") and (public_input or rolling or target))
            or (
                view.get("startedAt")
                and not view.get("resumeExits")
                and view.get("featureSha256") != req.get("featureSha256")
            )
            or (
                view.get("startedAt")
                and not view.get("resumeExits")
                and view.get("reviewSha256") != req.get("reviewSha256")
            )
            or (
                view.get("startedAt")
                and not view.get("resumeExits")
                and target != demo_three_strategy.target_of(view)
            )
            or req["model"] != demo_three.MODEL
            or (not catalog and req["contract"] != demo_three_strategy.CONTRACT)
            or (
                catalog
                and (
                    view.get("resumeExits")
                    or (not multi and req.get("strategyVersion") in ("4.0.0", "0.4.0", "0.3.0"))
                    or not all(isinstance(req[k], str) and len(req[k]) <= 64 for k in identity)
                )
            )
            or (
                view.get("startedAt")
                and not view.get("resumeExits")
                and catalog != bool(view.get("strategy"))
            )
            or not self.connected
            or not self._official(view)
            or not view.get("canThree")
            or ((view["pending"] or view["hasPosition"]) and not view.get("resumeExits"))
            or view["orderAccess"] is not False
        ):
            _refuse()
        if op == "demoExperiment" and (
            req["model"] != MODEL
            or req["contract"] != CONTRACT
            or not self.connected
            or not self._official(view)
            or not view.get("canExperiment")
            or view.get("pending")
            or view.get("hasPosition")
            or view.get("orderAccess") is not False
        ):
            _refuse()
        if op == "demoEnd":
            if not self.connected or view["finishing"] or view.get("resumeExits"):
                _refuse()
            self.cancelled.set()
            self.session.request_finish()
        keys = None
        if op == "demoConfigure":
            if not all(isinstance(req[k], str) and len(req[k]) <= 512 for k in CREDENTIALS):
                _refuse()
            try:
                parts = tuple(req[k] for k in CREDENTIALS)
                keys = DemoKeys(*parts) if req["uid"] else DemoLookup(*parts[1:])
            except Rejected:
                raise DemoError("authentication", "模拟凭据格式异常") from None
        if op in (
            "demoStart",
            "demoMonitor",
            "demoExperiment",
            "demoThree",
            "demoFifteen",
            "demoPair",
        ):
            self.cancelled.clear()
        self.revision = uuid4().hex
        self.busy = {
            "demoThree": "starting",
            "demoFifteen": "starting",
            "demoPair": "starting",
            "demoExperiment": "starting",
            "demoStart": "starting",
            "demoMonitor": "starting",
            "demoEnd": "finishing",
            "demoPause": "stopping",
        }.get(op, "checking")
        if op == "demoThree" and view.get("resumeExits"):
            op = "resumeThreeExits"
        if multi:
            identity.add("strategyLimit")
        payload = {k: req[k] for k in identity} if catalog else keys
        if immediate:
            payload = True
        if op == "demoPair":
            payload = (
                req["version"],
                req["manifest"],
                req["seats"],
                immediate,
                req.get("historical", False),
                *([req["moduleChoice"]] if "moduleChoice" in req else []),
            )
        if op == "demoFifteen":
            payload = (
                req["modelDigest"],
                immediate,
                bool(view.get("resumeExits")),
                req.get("strategySha256"),
                req.get("strategyLimit"),
                req.get("reviewSha256"),
                target,
            )
        self.pending = (
            op,
            (payload, target, req.get("reviewSha256"), public_input)
            if op == "demoThree"
            else payload,
        )
        self.wake.set()
        return {}

    def _marker(self, value):
        self.conn.execute(
            "INSERT INTO snapshots(at_ms,category,payload) VALUES(%s,%s,%s)",
            (now_ms(), MARKER, Jsonb({"configured": value})),
        )

    def _operate(self, op, keys):
        if op in ("demoConfigure", "demoVerify"):
            self.session.close()
            previous = _pending(self.conn)
            if keys is not None:
                if previous:
                    _refuse()
                demo_vault.save(keys)
                self._marker(True)
            # 只复核保存后实际可读取的条目。凭据不经过管理快照。
            view = self.session.connect(previous["account"] if previous else None)
            if op == "demoVerify":
                self._marker(True)
            return view
        if op == "demoDelete":
            if _pending(self.conn):
                _refuse()
            demo_vault.delete()
            self._marker(False)
            return _resting(self.conn)
        if op == "demoPair":
            version, manifest, seats, immediate, historical,*choices = keys
            if bool(self.session.snapshot().get("resumeExits")) != immediate:
                _refuse()
            return self.session.pair_minute(
                self.cancelled,
                version=version,
                historical=historical,
                **({"choice":choices[0]} if choices else {}),
                manifest=manifest,
                seats=seats,
                confirmed=True,
                fast_finish=immediate,
            )
        if op == "demoFifteen":
            digest, immediate, resume, policy, seats, mode, target = keys
            if bool(self.session.snapshot().get("resumeExits")) != resume:
                _refuse()
            return self.session.fifteen_minute(
                self.cancelled,
                digest,
                fast_finish=immediate,
                policy_digest=policy,
                seats=seats,
                mode=mode,
                target_percent=target,
            )
        if op in ("demoThree", "resumeThreeExits"):
            if self.session.snapshot()["resumeExits"] != (op == "resumeThreeExits"):
                _refuse()
            if op == "demoThree":
                pick, target, rolling, public_input = keys
                return self.session.three_minute(
                    self.cancelled,
                    identity=pick,
                    target_percent=target,
                    rolling=bool(rolling),
                    cost_aware=rolling in demo_three_strategy.COST_POLICIES,
                    trial=rolling == demo_three_strategy.TRIAL_REVIEW,
                    dynamic=rolling == demo_three_strategy.DYNAMIC_REVIEW,
                    public_input=public_input,
                )
            return self.session.three_minute(self.cancelled, fast_finish=keys is True)
        if op == "demoExperiment":
            return self.session.experiment(self.cancelled)
        if op in ("demoStart", "demoMonitor"):
            return self.session.research(self.cancelled, include_model=op == "demoStart")
        if op == "demoPause":
            return self.session.pause()
        if op == "demoRetire":
            return self.session.retire(confirmed=True)
        if op == "demoRecover":
            return self.session.recover(confirmed=True)
        if op == "demoEnd":
            return self.session.finish(immediate=keys is True)
        return self.session.tick()

    def _work(self, op, keys):
        try:
            return self._operate(op, keys)
        except Exception as exc:  # noqa: BLE001  外部异常只按白名单映射。
            self.session.request_pause()
            try:
                self.session.close()
                view = _resting(self.conn)
                if isinstance(exc, DemoError) and exc.kind == "missing" and not view["sessionId"]:
                    view["configured"] = False
            except Exception:  # noqa: BLE001  丢失数据库时不得清空待核实标记。
                view = {**self.view, "configured": None, "pending": True}
            row = getattr(exc, "session_fault", None) or demo_fault.details(
                exc, "connect" if op in ("demoVerify", "demoConfigure") else "session", now_ms()
            )
            error = _error(exc)
            if op == "demoPair" and isinstance(exc, Rejected) and error["kind"] == "unknown":
                error = {"kind": "pair_unavailable"}
            return dict(view, state="blocked", verified=False, canStart=False, fault=row, **error)

    async def _run(self):
        try:
            while not self.closed:
                if not self.pending:
                    try:
                        delay = PERIOD if self.connected else None
                        if delay and self.view.get("finishStep") == "second":
                            delay = min(delay, 1)
                        if delay and self.view.get("threeMinute") and self.view.get("pending"):
                            delay = min(
                                delay,
                                0.75
                                if (self.view.get("portfolio") or {}).get("checkingReceipt")
                                else 1.5,
                            )
                        if delay and self.view.get("finishImmediate") and self.view.get("verified"):
                            remaining = self.view.get("finishRemaining", [])
                            isolated = self.view.get("finishIsolated", [])
                            delay = 0.35 if not remaining or len(remaining) > len(isolated) else 1.5
                        scan = self.view.get("threeScan")
                        if (
                            delay
                            and scan
                            and (not scan["scanDone"] or self.view.get("scanWaiting"))
                            and self.view["state"] == "running"
                        ):
                            # 分批行情结束后仍可能有候选等待上笔核清。继续串行对账，
                            # 不等常规空闲周期，也不绕过回执/只读故障各自的退避。
                            fast = self.view.get("scanWaiting") and not self.view.get("pending")
                            delay = min(delay, 0.75 if fast else 1.5)
                        if (
                            delay
                            and self.view.get("nextFifteenAt")
                            and self.view["state"] == "running"
                        ):
                            remaining = self.view["nextFifteenAt"] - self.session.timeline_ms()
                            if (
                                5000 < remaining <= 15000
                                and self.view.get("verified")
                                and not self.view.get("pending")
                                and not self.view.get("hasPosition")
                                and not self.view.get("finishing")
                            ):
                                # 已核实空仓时，直接唤醒在真实签发窗内，避免先做另一轮串行账户查询。
                                delay = (remaining - 4990) / 1000
                            elif -1000 <= remaining < 15000:
                                delay = min(delay, max(0.2, (remaining - 6200) / 1000))
                            elif self.view.get("fifteenQueue") and not self.view.get("pending"):
                                delay = min(delay, 0.55)
                        point = self.view.get("assessment")
                        if (
                            delay
                            and self.view.get("nextThreeAt")
                            and self.view["state"] == "running"
                        ):
                            delay = min(
                                delay,
                                max(
                                    0.1,
                                    (self.view["nextThreeAt"] - self.session.timeline_ms()) / 1000,
                                ),
                            )
                        if delay and point and self.view["state"] == "running":
                            delay = min(
                                delay,
                                max(0.1, (point["nextAt"] - self.session.timeline_ms()) / 1000),
                            )
                        checks = self.view.get("recoveryChecks", self.view.get("readOnlyChecks"))
                        if delay and checks is not None:
                            count = (self.view.get("fault") or {}).get("faultCount", 1)
                            # 首次断连尽快只读探测，连续失败逐级退避。服务端限频仍由适配层强制执行。
                            delay = 0.75 if checks else min(10, 0.75 * 2 ** min(4, count - 1))
                        if delay and self.view.get("canRecover"):
                            delay = max(delay, 10)
                        await asyncio.wait_for(self.wake.wait(), delay)
                    except TimeoutError:
                        pass
                if self.closed:
                    break
                self.wake.clear()
                op, keys = self.pending or ("tick", None)
                self.pending = None
                if op in (
                    "demoFifteen",
                    "demoThree",
                    "demoPair",
                ) and not self.session.snapshot().get("resumeExits"):
                    seed = await asyncio.to_thread(self.resident.yield_market)
                    self.session.public_history = seed if op == "demoFifteen" else None
                try:
                    result = await asyncio.to_thread(self._work, op, keys)
                finally:
                    self.session.public_history = None
                self.resident.busy = bool(
                    result.get("threeMinute") and result.get("state") == "running"
                )
                keys = None
                if op == "tick" and any(
                    self.view.get(k) != result.get(k)
                    for k in (
                        "state",
                        "sessionId",
                        "pending",
                        "hasPosition",
                        "verified",
                        "resumeExits",
                        "canRecover",
                        "canRetire",
                    )
                ):
                    self.revision = uuid4().hex
                self.view = result
                self.connected = bool(
                    result.get("sessionId")
                    and result["state"] != "ended"
                    and result.get("source") in ("fixture", "okx_demo")
                )
                if not self.pending:
                    self.busy = None
        finally:
            self.pending = None
            self.resident.close()
            await asyncio.to_thread(self.session.close)

    async def close(self):
        self.closed = True
        self.cancelled.set()
        self.session.request_pause()
        self.wake.set()
        await self.task
