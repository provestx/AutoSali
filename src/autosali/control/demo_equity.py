"""只读本场已落账的 USDT 权益。时间取实际采样时刻，落账时间仅用于索引。"""

import re
from decimal import Decimal
from itertools import groupby

import psycopg
from psycopg import sql

from autosali.settings import Rejected

from .demo import STALE
from .demo_observe import SESSION_ID

MINUTES = (1, 5, 15, 60, 360, 1440)
BUCKETS = 144
AMOUNT = re.compile(r"-?[0-9]{1,70}(?:\.[0-9]{1,32})?")


def anchor(req, view):
    """请求的末点必须仍在已核实的本场快照内。允许读库期间有新回执。"""
    start = req.get("startedAt")
    sid = req.get("sessionId")
    stamp = req.get("through")
    if (
        set(req) != {"op", "sessionId", "startedAt", "through", "minutes"}
        or req["op"] != "demoEquity"
        or type(sid) is not str
        or not SESSION_ID.fullmatch(sid)
        or type(start) is not int
        or type(stamp) is not int
        or not 0 < start <= stamp < 253_402_300_800_000
        or type(req["minutes"]) is not int
        or req["minutes"] not in MINUTES
        or view.get("verified") is not True
        or view.get("source") != "okx_demo"
        or (view.get("account") or {}).get("source") != "okx_demo"
        or view.get("sessionId") != sid
        or view.get("startedAt") != start
    ):
        raise Rejected("权益查询与当前已核实的模拟会话不符")
    for point in view.get("series") or ():
        if point["at"] == stamp:
            return point["equity"]
    raise Rejected("权益查询已过期")


def _points(rows, lower, through):
    # 同毫秒只用最后一份回执。先识别真实缺测，再压缩，避免把抽样间距当作断线。
    previous = None
    segment = 0
    for stamp, group in groupby(rows, key=lambda row: row[0]):
        if type(stamp) is not int or (previous is not None and stamp <= previous):
            raise Rejected("权益采样时钟异常")
        if stamp > through:
            break
        if stamp < lower:
            continue
        if previous is not None and stamp - previous >= STALE:
            segment += 1
        for _, value in group:
            if type(value) is not str or not AMOUNT.fullmatch(value):
                raise Rejected("权益数值异常")
        yield {"at": stamp, "equity": value, "segment": segment}
        previous = stamp


def reduce_history(rows, req, equity):
    through = req["through"]
    duration = req["minutes"] * 60_000
    lower = max(req["startedAt"], through - duration)
    width = (through - lower) // BUCKETS + 1
    points = []
    count = 0
    for _, group in groupby(_points(rows, lower, through), lambda p: (p["at"] - lower) // width):
        samples = list(group)
        count += len(samples)
        # 保留每段的真实首尾与高低点，绝不以均值填充缺测。
        indices = range(len(samples))
        values = [Decimal(p["equity"]) for p in samples]
        chosen = {
            0,
            len(samples) - 1,
            min(indices, key=values.__getitem__),
            max(indices, key=values.__getitem__),
        }
        points.extend(samples[i] for i in sorted(chosen))
    if not points or points[-1]["at"] != through or points[-1]["equity"] != equity:
        raise Rejected("权益末点与当前回执不符")
    return {
        "source": "okx_demo",
        "sessionId": req["sessionId"],
        "startedAt": req["startedAt"],
        "through": through,
        "minutes": req["minutes"],
        "sampleCount": count,
        "points": points,
    }


def read_history(dsn, schema, req, equity):
    # 在独立工作线程短暂打开只读连接。不占用管理或会话连接，不执行迁移。
    lower = max(req["startedAt"], req["through"] - req["minutes"] * 60_000)
    with psycopg.connect(dsn, connect_timeout=2) as conn:
        conn.read_only = True
        conn.execute("SET LOCAL statement_timeout = '2000ms'")
        with conn.cursor(name="demo_equity") as cursor:
            cursor.execute(
                sql.SQL("""SELECT payload->'sampledAt', payload->'equity'
                    FROM {}.snapshots
                    WHERE category='demo_events' AND at_ms >= %s
                    AND payload->>'kind'='account' AND payload->>'source'='okx_demo'
                    AND payload->>'sessionId'=%s AND payload->>'startedAt'=%s
                    ORDER BY id""").format(sql.Identifier(schema)),
                (lower, req["sessionId"], str(req["startedAt"])),
            )
            return reduce_history(cursor, req, equity)
