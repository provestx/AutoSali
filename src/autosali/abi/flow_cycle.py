"""单场合成演练。只把实际策略决策转成预留及逐腿检查记录，不发送、撤销或推测成交。

外部宿主独立保管最新 pair_pin 和 pin。回执沿用 PairStore.acknowledge，随后以
已核对的最新库存锚、原流程锚 restore。失联后已检查的腿不重送，未决时只移交核查。
"""

from dataclasses import asdict, dataclass, replace
from time import monotonic_ns

from autosali.strategies.contract import encode
from autosali.updates.payload import decode, require, sha, trusted

from . import flow_runtime as runtime
from .demo_flow import Materials
from .forecast_group import REVIEW
from .local_risk import Result
from .pair_review import Inventory, Journal, Limits, PairIntent, review
from .pair_store import PairStore


@dataclass(frozen=True)
class Boundary:
    """由宿主每次现读。risk_ms 与 protection_ready 指本次独立复核，不沿用签发时的确认。"""

    account: str
    session: str
    selection: tuple
    manifest_sha256: str
    target_ms: int
    input_sha256: str
    now_ms: int
    uncertainty_ms: int
    risk_ms: int
    protection_ready: bool
    inventory: Inventory
    limits: Limits
    quotes: tuple
    additional_bps: dict
    force_exit: frozenset = frozenset()


@dataclass(frozen=True)
class State:
    pair_pin: str
    journal: Journal
    target_ms: int = 0
    checked_ms: int = 0
    manifest: str = ""
    plan: str = ""
    checked: tuple = ()
    next_state: bytes = b""
    pin: str = ""

    @property
    def trading_authority(self):
        return False


def _plan(forecast, decision):
    moves = [
        [
            c.leg.group,
            c.leg.symbol,
            *(str(x) for x in (c.leg.units, c.price, c.reserve_usdt, c.cost_usdt)),
        ]
        for c in decision.changes
    ]
    return sha(
        encode(
            [
                forecast.input_sha256,
                forecast.journal_pin,
                forecast.auxiliary_sha256,
                asdict(forecast.risk.anchors),
                decision.action,
                moves,
            ]
        )
    )


@dataclass(frozen=True)
class FlowCycle:
    store: PairStore

    def __post_init__(self):
        require(type(self.store) is PairStore, "仅限合成库存")

    def _body(self, s):
        return encode(
            [
                self.store._binding,
                s.target_ms,
                s.checked_ms,
                s.manifest,
                s.plan,
                s.checked,
                sha(s.next_state),
            ]
        )

    def _save(self, db, s):
        raw = self._body(s)
        db.execute("INSERT OR REPLACE INTO flow_cycle VALUES(1,?,?)", (raw, s.next_state))
        return replace(s, pin=sha(raw))

    def create(self, *, expected_pin):
        """只初始化一次。重启、错锚或历史损坏不得重建场次。"""
        require(type(expected_pin) is str)
        with self.store._transaction(write=True, short_wait=True) as db:
            journal, _, pin = self.store._read(db, expected_pin)
            db.execute(
                "CREATE TABLE flow_cycle(id INTEGER PRIMARY KEY CHECK(id=1), raw BLOB NOT NULL, market BLOB NOT NULL) STRICT"
            )
            return self._save(db, State(pin, journal))

    def restore(self, *, expected_pin, expected_flow):
        require(type(expected_pin) is type(expected_flow) is str, "恢复缺少两份独立锚")
        with self.store._transaction(short_wait=True) as db:
            journal, _, pin = self.store._read(db, expected_pin)
            row = db.execute("SELECT raw,market FROM flow_cycle WHERE id=1").fetchone()
        require(row, "场次未初始化")
        raw, market = row
        trusted(raw, expected_flow)
        _, target, checked_ms, manifest, plan, checked, _ = decode(raw)
        s = State(
            pin,
            journal,
            target,
            checked_ms,
            manifest,
            plan,
            tuple(map(tuple, checked)),
            market,
            expected_flow,
        )
        require(raw == self._body(s), "场次或估值状态漂移")
        return s

    def _check(self, expected):
        require(type(expected) is State)
        s = self.restore(expected_pin=expected.pair_pin, expected_flow=expected.pin)
        require(s == expected, "库存或流程已换代")
        return s

    def _commit(self, prior, current, guard, began):
        # 验证器、外部快照、策略估值均在锁外。锁内比较两份最新锚并共同提交。
        with self.store._transaction(write=True, short_wait=True) as db:
            journal, events, _ = self.store._read(db, prior.pair_pin)
            require(
                db.execute("SELECT raw,market FROM flow_cycle WHERE id=1").fetchone()
                == (self._body(prior), prior.next_state),
                "本格或该腿已消费",
            )
            if journal != current.journal:
                self.store._save(db, current.journal.checkpoint(), events)
                current = replace(current, pair_pin=self.store._read(db, None)[2])
            saved = self._save(db, current)
            latest = (
                guard.now_ms + guard.uncertainty_ms + (monotonic_ns() - began + 999999) // 1000000
            )
            require(
                latest < current.target_ms + REVIEW.step
                and latest - min(guard.risk_ms, guard.inventory.at_ms) <= guard.limits.max_age_ms,
                "提交前时钟、库存或风险已过期",
            )
            return saved

    def _decide(self, materials, forecast, state, journal, read):
        require(type(materials) is Materials and type(forecast) is runtime.Forecast)
        guard = read()
        t = forecast.target_ms
        binding = materials.binding
        require(
            type(guard) is Boundary
            and (guard.account, guard.session) == (self.store.account, self.store.session)
            and guard.selection == self.store.digests == forecast.selection == binding.digests
            and guard.manifest_sha256 == materials.digest == forecast.manifest_sha256
            and (not state.manifest or state.manifest == materials.digest)
            and guard.target_ms == t
            and binding.valid(t)
            and guard.input_sha256 == forecast.input_sha256
            and forecast.groups
            and all(
                g.receipt.synthetic and g.receipt.input_sha256 == forecast.input_sha256
                for g in forecast.groups
            )
            and forecast.journal_pin == sha(journal.checkpoint())
            and type(forecast.risk) is Result
            and forecast.risk.anchors.target_ms == t
            and forecast.risk.anchors.policy_sha256 == sha(materials.drift),
            "E_FLOW_STATE 场次、合成预测或独立风险身份变化",
        )
        now, u = guard.now_ms, guard.uncertainty_ms
        require(
            type(now) is type(u) is type(guard.risk_ms) is int
            and 0 <= u <= 1001
            and t <= guard.risk_ms <= now - u
            and now >= state.checked_ms
            and now + u < min(binding.until, t + REVIEW.step)
            and guard.protection_ready is True
            and not guard.force_exit
            and guard.inventory.risk_known
            and guard.inventory.isolated
            and guard.inventory.reconciled
            and guard.inventory.at_ms <= now - u
            and guard.limits.step_ms == REVIEW.step
            and not guard.limits.allow_increase,
            "E_FLOW_PROTECT 时钟、保护或风险未核清",
        )
        args = {
            "inventory": guard.inventory,
            "limits": guard.limits,
            "quotes": guard.quotes,
            "now_ms": now,
            "force_exit": guard.force_exit,
        }
        decision = runtime.decide(
            materials, forecast, journal=journal, additional_bps=guard.additional_bps, **args
        )
        if decision.action in ("OPEN", "REDUCE_ONLY"):
            require(len(decision.changes) == 2, "拒绝不完整配对")
            legs = tuple(c.leg for c in decision.changes)
            if decision.action == "REDUCE_ONLY":
                units = {leg.symbol: leg.units for leg in journal.positions}
                legs = tuple(replace(p, units=units[p.symbol] + p.units) for p in legs)
            intent = PairIntent(
                legs, t, t + REVIEW.step, min(t + REVIEW.step, binding.until), decision.reason
            )
            # decide 丢弃假设状态。按实际缩量后张数重作原生审查，不能信任外部拼装的 Ticket。
            actual = review(journal, intent, **args)
            require(
                actual.action == decision.action and actual.changes == decision.changes,
                "复验实际可执行量不符",
            )
            decision = actual
        return guard, decision

    def reserve(self, materials, forecast, *, expected, read):
        """返回 (新锚点, 原生复评)。FLAT、RETAIN 同样消费目标，保护移交不推进。"""
        prior = self._check(expected)
        t = forecast.target_ms
        require(
            (not prior.target_ms or t == prior.target_ms + REVIEW.step)
            and all(x.target_ms < t for x in prior.journal.tickets)
            and not prior.journal.pending
            and not prior.journal.residual,
            "E_FLOW_PROTECT 重复、跳格、未决或残仓",
        )
        began = monotonic_ns()
        guard, decision = self._decide(materials, forecast, prior, prior.journal, read)
        if decision.action == "PROTECT_ONLY":
            return prior, decision
        current = State(
            prior.pair_pin,
            decision.state,
            t,
            guard.now_ms,
            materials.digest,
            _plan(forecast, decision),
            (),
            forecast.next_state,
        )
        return self._commit(prior, current, guard, began), decision

    def before_leg(self, materials, forecast, key, *, expected, read):
        """仅记录一次合成提交前检查。未知、部分成交、撤单或终态均阻断后续新腿。"""
        prior = self._check(expected)
        batch = tuple(x for x in prior.journal.tickets if x.target_ms == prior.target_ms)
        require(
            prior.target_ms == forecast.target_ms
            and prior.next_state == forecast.next_state
            and len(batch) == 2
            and key in {x.key for x in batch}
            and key not in prior.checked
            and all(
                x.status == ("open" if x.key in prior.checked else "unknown") and not x.filled
                for x in batch
            ),
            "E_FLOW_PROTECT 本腿已检查、上一腿回执未核清或需要保护",
        )
        # 仅为重算本组原始估值构造只读视图，库内在途预留始终保留。
        base = replace(
            prior.journal, tickets=tuple(x for x in prior.journal.tickets if x not in batch)
        )
        began = monotonic_ns()
        guard, decision = self._decide(materials, forecast, prior, base, read)
        require(
            _plan(forecast, decision) == prior.plan
            and all(x.ack_ms <= guard.inventory.at_ms for x in batch),
            "E_FLOW_PROTECT 提交前盘口、风险、数量或时钟变化",
        )
        current = replace(prior, checked_ms=guard.now_ms, checked=(*prior.checked, key))
        return self._commit(prior, current, guard, began)

    def protect(self, *, expected, inventory, limits, quotes, now_ms, force_exit=frozenset()):
        """保护独立于模型有效期和调用方原件。保留所有未知委托与实际余仓。"""
        s = self._check(expected)
        return review(
            s.journal,
            None,
            inventory=inventory,
            limits=limits,
            quotes=quotes,
            now_ms=now_ms,
            force_exit=force_exit,
        )
