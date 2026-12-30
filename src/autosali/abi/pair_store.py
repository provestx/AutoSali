"""单场合成配对的本地 SQLite 存储。没有账户连接、订单发送或真实保护能力。

每个操作独立开关连接。写入先锁定再复读，预留或回执与库存同一事务提交。
文件内摘要用于损坏检测。核对整库回退须由调用者在独立可信位置保留并传入
最近的 snapshot().pin。身份与摘要均为离线夹具，不能替代验签、身份认证。
"""

import json
import os
import re
import sqlite3
import stat
from contextlib import closing, contextmanager
from dataclasses import dataclass
from decimal import Context, Decimal, localcontext
from pathlib import Path

from autosali.settings import Rejected
from autosali.updates.payload import decode, require, sha

from .pair_review import ZERO, Journal, Review, review


def _encode(data):
    return json.dumps(data, separators=(",", ":"), allow_nan=False).encode()


def _pin(binding, digest, events):
    return sha(_encode([binding, digest, [(n, sha(body)) for n, body in events]]))


def _amount(value, *, signed=False):
    require(
        type(value) is Decimal
        and value.is_finite()
        and value.as_tuple().exponent >= -24
        and value.adjusted() < 24
        and (signed or value >= 0),
        "合成回执的数量或现金流无效",
    )
    return str(value)


@dataclass(frozen=True, slots=True)
class Snapshot:
    journal: Journal
    fees: Decimal
    funding: Decimal
    cursor: int
    pin: str


@dataclass(frozen=True, slots=True)
class PairStore:
    path: Path
    account: str
    session: str
    digests: tuple[str, ...]

    def __post_init__(self):
        require(
            isinstance(self.path, Path)
            and self.path.is_absolute()
            and type(self.account) is str
            and re.fullmatch(r"synthetic-[A-Za-z0-9_.-]{1,54}", self.account)
            and type(self.session) is str
            and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", self.session)
            and type(self.digests) is tuple
            and len(self.digests) == 4
            and all(type(d) is str and re.fullmatch("[0-9a-f]{64}", d) for d in self.digests),
            "缺少合成账户、场次或有序的宿主、模型、权重、策略摘要",
        )

    @property
    def _binding(self):
        return sha(_encode(["synthetic-pair.v1", self.account, self.session, self.digests]))

    @contextmanager
    def _transaction(self, *, write=False, short_wait=False):
        try:
            info = self.path.lstat()
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "合成检查点文件类型不符")
            with (
                closing(
                    sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, isolation_level=None)
                ) as db,
                db,
            ):
                # 快照和离线登记遇锁尽快失败。保护回读与原有写入沿用默认等待。
                if short_wait:
                    db.execute("PRAGMA busy_timeout=50")
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        except (sqlite3.Error, OSError):
            raise Rejected("合成配对存储不可用，须重新核对状态") from None

    @classmethod
    def create(cls, path, *, account, session, digests, initial=None):
        """显式新建，永不覆盖。initial 可含原仓和未决预留，已有回执须从原库重连。"""
        store = cls(Path(path).absolute(), account, session, digests)
        journal = Journal() if initial is None else initial
        require(
            type(journal) is Journal and not any(t.sequence for t in journal.tickets),
            "不得用已消费回执的库存替代原场次",
        )
        raw = journal.checkpoint()
        try:
            os.close(os.open(store.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except OSError:
            raise Rejected("合成场次文件已存在或无法创建") from None
        with store._transaction(write=True) as db:
            db.execute(
                "CREATE TABLE pair_state(id INTEGER PRIMARY KEY CHECK(id=1), "
                "binding TEXT NOT NULL, raw BLOB NOT NULL, digest TEXT NOT NULL, "
                "pin TEXT NOT NULL) STRICT"
            )
            db.execute(
                "CREATE TABLE pair_receipts(number INTEGER PRIMARY KEY, body BLOB NOT NULL) STRICT"
            )
            store._save(db, raw, [])
        return store

    @classmethod
    def open(cls, path, *, account, session, digests, expected_pin=None):
        store = cls(Path(path).absolute(), account, session, digests)
        store.snapshot(expected_pin=expected_pin)
        return store

    def _save(self, db, raw, events):
        digest = sha(raw)
        pin = _pin(self._binding, digest, events)
        db.execute(
            "INSERT OR REPLACE INTO pair_state VALUES(1, ?, ?, ?, ?)",
            (self._binding, raw, digest, pin),
        )

    def _read(self, db, expected_pin):
        row = db.execute("SELECT binding, raw, digest, pin FROM pair_state WHERE id=1").fetchone()
        require(row and row[0] == self._binding, "合成账户、场次或组合不一致")
        binding, raw, digest, pin = row
        events = db.execute("SELECT number, body FROM pair_receipts ORDER BY number").fetchall()
        require(pin == _pin(binding, digest, events), "合成回执记录或库存摘要损坏")
        require(expected_pin is None or expected_pin == pin, "合成检查点已换代或发生回退")
        return Journal.restore(raw, digest), events, pin

    def load(self) -> Journal:
        with self._transaction() as db:
            return self._read(db, None)[0]

    def snapshot(self, *, expected_pin=None) -> Snapshot:
        with self._transaction(short_wait=True) as db:
            journal, events, pin = self._read(db, expected_pin)
        fees = funding = ZERO
        with localcontext(Context(prec=96)):
            for _, body in events:
                *_, fee, cash = decode(body)
                fees += Decimal(fee)
                funding += Decimal(cash)
        return Snapshot(journal, fees, funding, len(events), pin)

    def review(
        self,
        intent,
        *,
        inventory,
        limits,
        quotes,
        now_ms,
        force_exit=frozenset(),
        expected_pin=None,
    ) -> Review:
        """只在持锁复读后运行原配对验收器，外部不能提交预先算好的覆盖状态。"""
        with self._transaction(write=True) as db:
            journal, events, _ = self._read(db, expected_pin)
            result = review(
                journal,
                intent,
                inventory=inventory,
                limits=limits,
                quotes=quotes,
                now_ms=now_ms,
                force_exit=force_exit,
            )
            if result.state != journal:
                self._save(db, result.state.checkpoint(), events)
        return result

    def acknowledge(
        self,
        key,
        *,
        sequence,
        status,
        filled,
        ack_ms,
        fee=ZERO,
        funding=ZERO,
        event_no=None,
        expected_pin=None,
    ) -> Journal:
        """sequence 是每腿连续序号，event_no 可另验全场接收顺序与时钟。filled 是累计绝对张数。

        fee、funding 均为本次增量。重复投递比对原报文，旧回执不得重置当前库存。
        """
        require(
            type(key) is tuple
            and len(key) == 3
            and type(key[0]) is type(key[2]) is str
            and type(key[1]) is int
            and type(sequence) is int
            and 0 < sequence < 2**63
            and type(status) is str
            and type(ack_ms) is int
            and 10**12 <= ack_ms < 10**13
            and (event_no is None or type(event_no) is int and event_no > 0),
            "合成回执标识、序号或时间不符",
        )
        with self._transaction(write=True) as db:
            journal, events, _ = self._read(db, expected_pin)
            old = next((t for t in journal.tickets if key == t.key), None)
            require(old is not None, "回执没有对应本场预留")
            body = _encode(
                [
                    key,
                    sequence,
                    status,
                    _amount(filled),
                    ack_ms,
                    _amount(fee),
                    _amount(funding, signed=True),
                ]
            )
            if sequence <= old.sequence:
                require(
                    any(b == body and (event_no is None or event_no == n) for n, b in events),
                    "重复回执与原记录冲突",
                )
                return journal
            number = len(events) + 1
            require(
                sequence == old.sequence + 1 and (event_no is None or event_no == number),
                "缺少前序合成回执",
            )
            if event_no is not None:
                require(all(t.ack_ms <= ack_ms for t in journal.tickets), "全场接收时钟倒退")
            require(not fee or filled != old.filled, "没有新增成交不得计成交费")
            updated = journal.acknowledge(
                key, sequence=sequence, status=status, filled=filled, ack_ms=ack_ms
            )
            db.execute("INSERT INTO pair_receipts VALUES (?, ?)", (number, body))
            events.append((number, body))
            self._save(db, updated.checkpoint(), events)
        return updated
