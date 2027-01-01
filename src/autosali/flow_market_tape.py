"""公开观察的逐格收件锚。与原文目录分离，保留真实成交额、规格和连续估值。"""

import os
import sqlite3
import stat
from contextlib import closing, contextmanager
from decimal import Decimal, localcontext
from pathlib import Path

from .abi.flow_receipts import Exclusions, Label
from .abi.forecast_group import HORIZONS
from .flow_market_feed import MINUTE, STEP
from .strategies.contract import encode
from .updates.payload import decode, require, sha, trusted


def folder(path):
    path = Path(path).absolute()
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    s = path.lstat()
    require(
        stat.S_ISDIR(s.st_mode) and s.st_uid == os.getuid() and not s.st_mode & 0o077,
        "观察档须为当前用户私有",
    )
    return path


class Tape:
    def __init__(self, root, manifest):
        self.root = folder(Path(root) / "flow-observations" / manifest)
        self.archive = folder(self.root / "receipts")
        self.path = self.root / "anchors.sqlite"
        try:
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            pass
        with self.connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS tape(t INTEGER PRIMARY KEY, forecast TEXT NOT NULL, data BLOB NOT NULL, pin TEXT NOT NULL, labels TEXT, state BLOB, state_pin TEXT) STRICT"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS schedules(id INTEGER PRIMARY KEY, data BLOB, pin TEXT) STRICT"
            )

            db.execute(
                "CREATE TABLE IF NOT EXISTS progress(t INTEGER PRIMARY KEY, data BLOB NOT NULL) STRICT"
            )

    def diagnostic(self, t, metrics):
        """匿名观察进度，不作为收件或授权依据。"""
        require(metrics["targetMs"] == t)
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO progress VALUES(?,?)", (t, encode(metrics)))

    @contextmanager
    def connect(self):
        s = self.path.lstat()
        require(
            stat.S_ISREG(s.st_mode)
            and s.st_nlink == 1
            and not s.st_mode & 0o077
            and s.st_uid == os.getuid(),
            "观察锚文件不安全",
        )
        with (
            closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=0.05)) as db,
            db,
        ):
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA synchronous=FULL")
            yield db

    def schedules(self, updated=None):
        with self.connect() as db:
            if updated is not None:
                raw = encode(updated)
                db.execute("INSERT OR REPLACE INTO schedules VALUES(1,?,?)", (raw, sha(raw)))
                return
            row = db.execute("SELECT data,pin FROM schedules WHERE id=1").fetchone()
            if not row:
                return {}
            trusted(*row)
            return decode(row[0])

    def record(self, t, pin, q15, specs):
        data = encode([t, pin, q15, {k: specs[k] for k in q15}])
        with self.connect() as db:
            db.execute(
                "INSERT INTO tape(t,forecast,data,pin) VALUES(?,?,?,?)", (t, pin, data, sha(data))
            )

    def data(self, t):
        with self.connect() as db:
            row = db.execute("SELECT data,pin,forecast FROM tape WHERE t=?", (t,)).fetchone()
        require(row, "缺少观察原件")
        raw, pin, forecast = row
        trusted(raw, pin)
        stamp, f, q15, specs = decode(raw)
        require((stamp, f) == (t, forecast), "观察时段或摘要不符")
        return forecast, q15, specs

    def observed_since(self, start, end):
        with self.connect() as db:
            return {
                row[0] for row in db.execute("SELECT t FROM tape WHERE t>=? AND t<?", (start, end))
            }

    def pins(self, t):
        with self.connect() as db:
            return dict(
                db.execute(
                    "SELECT t,labels FROM tape WHERE t BETWEEN ? AND ? ORDER BY t",
                    (t - 104 * STEP, t - 9 * STEP),
                )
            )

    def save_labels(self, t, pin):
        with self.connect() as db:
            require(
                db.execute(
                    "UPDATE tape SET labels=? WHERE t=? AND labels IS NULL", (pin, t)
                ).rowcount
                == 1,
                "标签重复",
            )

    def prior(self, t, session):
        with self.connect() as db:
            row = db.execute("SELECT state,state_pin FROM tape WHERE t=?", (t - STEP,)).fetchone()
            if row and row[0] is not None:
                trusted(*row)
                return row
            count = db.execute(
                "SELECT count(*) FROM tape WHERE t>=? AND t<?", (t - 95 * STEP, t)
            ).fetchone()[0]
        if count != 95:
            return None
        prefix = [[stamp // MINUTE, self.data(stamp)[1]] for stamp in range(t - 95 * STEP, t, STEP)]
        pin = session.kernel.marks.digest(prefix)
        raw = session.warm(t, prefix, history_pin=pin)
        return raw, sha(raw)

    def advance(self, t, raw):
        with self.connect() as db:
            require(
                db.execute(
                    "UPDATE tape SET state=?,state_pin=? WHERE t=? AND state IS NULL",
                    (raw, sha(raw), t),
                ).rowcount
                == 1,
                "估值重复",
            )
            db.execute(
                "UPDATE tape SET state=NULL,state_pin=NULL WHERE t<? AND state IS NOT NULL",
                (t - 2 * STEP,),
            )


def _outcomes(feed, t, spec):
    # C 的起点为开于 T-1 分钟的已确认收盘。最长标签覆盖 121 条连续确认线。
    end = t + 120 * MINUTE
    bars = feed.bars(spec, end, 121)
    name = spec["instId"]
    with localcontext() as ctx:
        ctx.prec = 40
        labels = []
        for h in HORIZONS:
            a, b = bars[0], bars[h // 60]
            value = (
                (b.close / a.close - 1) * Decimal(10000) if a.contracts and b.contracts else None
            )
            labels.append(
                Label(t, name, h, t + h * 1000, value, b.received_ms, b.uncertainty_ms, False)
            )
    return tuple(labels)


def _independent(feed, t, spec):
    # 缺标另查实时成交线端点。不能靠第一次未返回而排除整币。
    bars = feed.bars(spec, t + 120 * MINUTE, 121, recent=True)
    return tuple(h for h in HORIZONS if not bars[0].contracts or not bars[h // 60].contracts)


def evaluate(feed, t, specs, deadline):
    data, errors = feed.batch(lambda k: _outcomes(feed, t, specs[k]), specs, deadline)
    require(not errors, "四期实际成交线暂缺 " + ",".join(list(errors)[:3]))
    rows = tuple(row for name in specs for row in data[name])
    missing = {r.symbol for r in rows if r.value_bps is None}
    at = max(r.received_ms + r.uncertainty_ms for r in rows)
    if missing:
        proof, errors = feed.batch(lambda k: _independent(feed, t, specs[k]), missing, deadline)
        require(not errors, "缺标独立复核暂缺")
        feed.until(at)
        stamp, u = feed.clock()
        at = stamp + u
        evidence = Exclusions(t, proof, stamp, u, False)
    else:
        evidence = None
    feed.until(at)
    return rows, evidence
