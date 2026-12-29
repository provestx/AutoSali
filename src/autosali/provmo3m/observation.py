"""已核验研究头的独立时钟和只追加观察账本。没有策略或交易入口。"""

import hashlib
from decimal import Decimal

from . import DAY, MINUTE, NS, SWAPS, encode
from .evidence import outcome, uid
from .schedule import LEAD


def prepare(db):
    # 旧 event、todo 和导出格式继续只处理原本的 3 分钟样本。
    db.executescript("""
    CREATE TABLE IF NOT EXISTS component_session(
      session_id TEXT PRIMARY KEY, model_digest TEXT NOT NULL, version TEXT NOT NULL,
      source TEXT NOT NULL, horizon_seconds INTEGER NOT NULL, available_at_ms INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS component_prediction(
      prediction_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, model_digest TEXT NOT NULL,
      source TEXT NOT NULL, symbol TEXT NOT NULL, horizon_seconds INTEGER NOT NULL,
      target_start_ms INTEGER NOT NULL, target_end_ms INTEGER NOT NULL,
      cutoff_ms INTEGER NOT NULL, generated_at_ms INTEGER NOT NULL, available_at_ms INTEGER NOT NULL,
      body BLOB NOT NULL, sha TEXT NOT NULL,
      UNIQUE(session_id,symbol,target_start_ms,horizon_seconds),
      CHECK(target_end_ms=target_start_ms+horizon_seconds*1000),
      CHECK(cutoff_ms<=generated_at_ms AND generated_at_ms<=available_at_ms
            AND available_at_ms<target_start_ms));
    CREATE TABLE IF NOT EXISTS component_pending(
      prediction_id TEXT PRIMARY KEY, source TEXT NOT NULL, due INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS component_pending_due ON component_pending(source,due);
    CREATE INDEX IF NOT EXISTS component_due ON component_prediction(source,target_end_ms);
    CREATE INDEX IF NOT EXISTS component_start ON component_prediction(source,target_start_ms);
    CREATE TABLE IF NOT EXISTS component_path(
      prediction_id TEXT NOT NULL, revision INTEGER NOT NULL, bar_ids BLOB NOT NULL,
      PRIMARY KEY(prediction_id,revision));
    CREATE TABLE IF NOT EXISTS component_label(
      prediction_id TEXT NOT NULL, session_id TEXT NOT NULL, horizon_seconds INTEGER NOT NULL,
      target_start_ms INTEGER NOT NULL, target_end_ms INTEGER NOT NULL,
      revision INTEGER NOT NULL, status TEXT NOT NULL, available_at_ms INTEGER NOT NULL,
      start_id TEXT, end_id TEXT, start_px TEXT, end_px TEXT, return_bps REAL, label_up INTEGER,
      PRIMARY KEY(prediction_id,revision),
      CHECK(target_end_ms=target_start_ms+horizon_seconds*1000 AND available_at_ms>=target_end_ms));
    """)


def bind(tape):
    model = tape.component
    tape.db.execute(
        "INSERT INTO component_session VALUES(?,?,?,?,?,?) ON CONFLICT(session_id) DO NOTHING",
        (tape.sid, model.digest, model.version, tape.source, model.observation, tape.clock()),
    )


def next_target(after, horizon):
    step = horizon * 1000
    target = (after // step + 1) * step
    # 15 分钟共同日历每天 95 格，末格起点 23:30 UTC。
    if horizon == 900 and target % DAY > DAY - 30 * MINUTE:
        return target + step
    return target


class ObservationSchedule:
    """独立 UTC 网格。3 分钟旧头沿用同一观察样本，其他头不依赖其成功与否。"""

    def __init__(self, started, *, standalone=False):
        self.standalone = standalone
        self.started = started
        self.target = None

    def issue(self, tape, recorder, at):
        model = tape.component
        if model is None or (model.observation == 180 and not self.standalone):
            return
        if self.target is None:
            self.target = next_target(self.started, model.observation)
        t = self.target
        cutoff = t - (5000 if model.observation == 900 else LEAD)
        if at < cutoff:
            return
        self.target = next_target(max(at, t), model.observation)
        with tape.batch():
            if self.started > cutoff or at >= t or recorder.clock_failure(cutoff):
                tape.health(
                    "component_clock_gap", scheduledAtMs=t, horizonSeconds=model.observation
                )
                return
            for sym in SWAPS:
                tape.compare_component(sym, t, cutoff, t - MINUTE, uid(), [])


def seal(tape, row, generated_mono, confirmed, mono):
    """仅在预测正文事务提交后登记可用时间。无回执、跨时钟、到点后写入均不生成标签。"""
    start, generated = row["scheduledAtMs"], row["generatedAtMs"]
    at = tape.clock()
    delta = mono - generated_mono
    if not (
        row["cutoffMs"] <= generated <= row["writtenAtMs"] <= confirmed <= at < start
        and delta >= 0
        and abs((confirmed - generated) * NS - delta) <= 100 * NS
    ):
        tape.health("component_unsealed", sampleId=row["sampleId"])
        return
    content = encode(row)
    checksum = hashlib.sha256(content).hexdigest()
    if not tape.db.execute(
        "SELECT 1 FROM event WHERE id=? AND sha=?", (row["eventId"], checksum)
    ).fetchone():
        return
    model = row["component"]
    h = model["horizonSeconds"]
    session = tape.db.execute(
        "SELECT model_digest,source,horizon_seconds,available_at_ms FROM component_session WHERE session_id=?",
        (tape.sid,),
    ).fetchone()
    if not session or session[:3] != (model["digest"], tape.source, h) or session[3] > at:
        tape.health("component_session_mismatch")
        return
    tape.db.execute(
        "INSERT INTO component_prediction VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            row["eventId"],
            tape.sid,
            model["digest"],
            tape.source,
            row["symbol"],
            h,
            start,
            start + h * 1000,
            row["cutoffMs"],
            generated,
            at,
            content,
            checksum,
        ),
    )
    tape.db.execute(
        "INSERT INTO component_pending VALUES(?,?,?)",
        (row["eventId"], tape.source, start + h * 1000),
    )


def settle(tape, *, changed=None):
    """900 秒要求路径全部确认。旧时效仍按原端点口径，修订另记。"""
    at = tape.clock()
    where = """p.prediction_id IN
        (SELECT prediction_id FROM component_pending WHERE source=? AND due<=?)"""
    values = (tape.source, at)
    if changed:
        symbol, boundary = changed
        where = """p.symbol=? AND p.target_start_ms BETWEEN ? AND ?
        AND p.target_end_ms BETWEEN ? AND ?
        AND (p.horizon_seconds=900 OR p.target_start_ms=? OR p.target_end_ms=?)"""
        values = (symbol, boundary - 900000, boundary, boundary, at, boundary, boundary)
    query = (
        """SELECT p.prediction_id,p.session_id,p.symbol,p.horizon_seconds,
            p.target_start_ms,p.target_end_ms,l.revision,l.status,l.start_id,l.end_id,l.available_at_ms
        FROM component_prediction p LEFT JOIN component_label l
          ON p.prediction_id=l.prediction_id AND l.revision=(
            SELECT max(revision) FROM component_label WHERE prediction_id=p.prediction_id)
        WHERE p.source=? AND """
        + where
    )
    for pid, sid, sym, h, start, end, rev, prior, old_a, old_b, last in tape.db.execute(
        query, (tape.source, *values)
    ).fetchall():
        if last and last > at:
            continue
        boundaries = range(start, end + 1, MINUTE) if h == 900 else (start, end)
        bars = [tape.public_bar(sym, tape.source, k - MINUTE, at) for k in boundaries]
        a, b = bars[0], bars[-1]
        ids = (a and a["barId"], b and b["barId"])
        path = encode([bar and bar["barId"] for bar in bars])
        valid = all(
            bar and Decimal(bar["volume"]) > 0 and Decimal(bar["close"]) > 0 for bar in bars
        )
        if not valid and prior != "mature" and at < end + 2 * MINUTE:
            continue
        status = "mature" if valid else "missing"
        if (
            ids == (old_a, old_b)
            and status == prior
            and (
                h != 900
                or tape.db.execute(
                    "SELECT bar_ids FROM component_path WHERE prediction_id=? AND revision=?",
                    (pid, rev),
                ).fetchone()
                == (path,)
            )
        ):
            continue
        tape.db.execute("DELETE FROM component_pending WHERE prediction_id=?", (pid,))
        if h == 900:
            tape.db.execute("INSERT INTO component_path VALUES(?,?,?)", (pid, (rev or 0) + 1, path))
        prices = (a and a["close"], b and b["close"])
        result = outcome(*prices) if valid else {}
        tape.db.execute(
            "INSERT INTO component_label VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                pid,
                sid,
                h,
                start,
                end,
                (rev or 0) + 1,
                status,
                at,
                *ids,
                *prices,
                result.get("returnBps"),
                result.get("labelUp"),
            ),
        )


def results(home, seconds):
    """本机只读。按实际时效返回最近 50 个观察样本，绝不借用旧 180 秒导出标签。"""
    from contextlib import closing

    from ..updates.data_model import OBSERVATION
    from .tape import checked, database

    if seconds not in OBSERVATION:
        raise ValueError
    records = []
    with closing(database(home)) as db:
        query = """SELECT p.body,p.sha,p.available_at_ms,p.target_end_ms,
             l.available_at_ms,l.revision,l.status,l.return_bps
           FROM component_prediction p LEFT JOIN component_label l
            ON l.prediction_id=p.prediction_id AND l.revision=(
              SELECT max(revision) FROM component_label WHERE prediction_id=p.prediction_id)
           WHERE p.horizon_seconds=? ORDER BY p.target_start_ms DESC, p.rowid DESC LIMIT 50"""
        for body, checksum, at, end, ready, rev, status, bps in db.execute(query, (seconds,)):
            row = checked(body, checksum)
            if (
                row["component"]["horizonSeconds"] != seconds
                or end != row["scheduledAtMs"] + seconds * 1000
            ):
                raise ValueError
            records.append(
                {
                    "sessionId": row["sessionId"],
                    "predictionId": row["eventId"],
                    "symbol": row["symbol"],
                    "source": row["marketSource"],
                    "component": row["component"],
                    "cutoffMs": row["cutoffMs"],
                    "availableAtMs": at,
                    "targetStartMs": row["scheduledAtMs"],
                    "targetEndMs": end,
                    "labelAvailableAtMs": ready,
                    "revision": rev,
                    "status": status or "pending",
                    "returnBps": bps,
                }
            )
    return {"horizonSeconds": seconds, "observations": records}
