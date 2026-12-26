"""PostgreSQL 迁移与可重入行情存储。仅使用专用命名空间。"""

import re
from contextlib import contextmanager
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from autosali.settings import setting

from .market import PriceKind, gaps, window
from .models import Candle
from .okx.wire import Rejected, check_symbol, now_ms

MIGRATIONS = Path(__file__).with_name("sql")


SCHEMA = "autosali"
LEGACY_SCHEMA = "autookx"


def namespace(conn, *, required=False):
    found = conn.execute(
        "SELECT nspname FROM pg_namespace WHERE nspname IN (%s,%s)", (SCHEMA, LEGACY_SCHEMA)
    ).fetchall()
    if len(found) > 1 or (required and not found):
        raise Rejected("数据库命名空间缺失或存在两套，停止以免读取错误账户")
    return found[0][0] if found else SCHEMA


def select_path(conn):
    schema = namespace(conn, required=True)
    conn.execute(sql.SQL("SET search_path TO {}, pg_temp").format(sql.Identifier(schema)))
    return schema


def migrate(conn: psycopg.Connection, schema: str) -> None:
    if not re.fullmatch(r"(?:autosali|autookx)(?:_[a-z0-9_]+)?", schema):
        raise Rejected("无效数据库命名空间")
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(6291802516)")
        conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema)))
        conn.execute(sql.SQL("SET search_path TO {}, pg_temp").format(sql.Identifier(schema)))
        conn.execute(
            "CREATE TABLE IF NOT EXISTS revisions (name text PRIMARY KEY, digest text NOT NULL)"
        )
        versions = dict(conn.execute("SELECT name,digest FROM revisions"))
        scripts = sorted(MIGRATIONS.glob("[0-9]*.sql"))
        if not scripts or set(versions) != {p.name for p in scripts[: len(versions)]}:
            raise Rejected("数据库迁移列表异常")
        for file in scripts:
            script = file.read_text(encoding="utf-8")
            digest = sha256(script.encode()).hexdigest()
            if file.name in versions:
                if versions[file.name] != digest:
                    raise Rejected("已应用的迁移内容发生变化")
                continue
            conn.execute(script)
            conn.execute("INSERT INTO revisions VALUES (%s,%s)", (file.name, digest))


@contextmanager
def database(dsn: str | None = None, *, schema=None):
    dsn = dsn or setting("AUTOSALI_DSN")
    if not dsn:
        raise Rejected("缺少专用 PostgreSQL 连接配置 AUTOSALI_DSN")
    with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as conn:
        migrate(conn, namespace(conn) if schema is None else schema)
        yield conn


class MarketStore:
    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def write(self, items: list[Candle], kind: PriceKind, received_ms: int) -> int:
        if not items:
            return 0
        for item in items:
            check_symbol(item.symbol)
            if not item.confirmed or item.end_ms > received_ms:
                raise Rejected("未确认或未来 K 线不可入库")
            if not all(
                x.is_finite()
                for x in (item.open, item.high, item.low, item.close, item.quote_volume)
            ):
                raise Rejected("行情含非有限值")
        with self.conn.transaction():
            self.conn.execute(
                "CREATE TEMP TABLE IF NOT EXISTS incoming_bars (LIKE bars INCLUDING CONSTRAINTS) ON COMMIT DELETE ROWS"
            )
            self.conn.execute("TRUNCATE pg_temp.incoming_bars")
            with self.conn.cursor().copy("COPY pg_temp.incoming_bars FROM STDIN") as copy:
                for item in items:
                    copy.write_row(
                        (
                            item.symbol,
                            kind,
                            item.interval_ms,
                            item.start_ms,
                            item.open,
                            item.high,
                            item.low,
                            item.close,
                            item.quote_volume,
                            True,
                            received_ms,
                        )
                    )
            n = self.conn.execute(
                "INSERT INTO bars SELECT * FROM pg_temp.incoming_bars ORDER BY symbol,interval_ms,start_ms ON CONFLICT DO NOTHING"
            ).rowcount
            different = self.conn.execute("""
                SELECT 1 FROM bars b JOIN pg_temp.incoming_bars i USING(symbol,kind,interval_ms,start_ms)
                WHERE (b.o,b.h,b.l,b.c,b.quote_volume) IS DISTINCT FROM (i.o,i.h,i.l,i.c,i.quote_volume)
                LIMIT 1""").fetchone()
            if different:
                raise Rejected("已确认 K 线冲突，禁止静默覆盖")
            return n

    def missing(
        self, symbol: str, kind: PriceKind, interval: int, start: int, end: int
    ) -> list[tuple[int, int]]:
        window(symbol, interval, start, end)
        rows = self.conn.execute(
            """SELECT start_ms FROM bars WHERE symbol=%s AND kind=%s
           AND interval_ms=%s AND start_ms>=%s AND start_ms<%s ORDER BY start_ms""",
            (symbol, kind, interval, start, end),
        )
        return gaps((r[0] for r in rows), start, end, interval)

    def read(
        self, symbol: str, kind: PriceKind, interval: int, start: int, end: int
    ) -> list[Candle]:
        window(symbol, interval, start, end)
        rows = self.conn.execute(
            """SELECT symbol,start_ms,interval_ms,o,h,l,c,quote_volume,confirmed
                    FROM bars WHERE symbol=%s AND kind=%s AND interval_ms=%s AND start_ms>=%s AND start_ms<%s
                    ORDER BY start_ms""",
            (symbol, kind, interval, start, end),
        )
        return [Candle(*row) for row in rows]

    def write_funding(self, symbol: str, rates: dict[int, Decimal]) -> int:
        check_symbol(symbol)
        with self.conn.transaction(), self.conn.cursor() as c:
            c.executemany(
                """INSERT INTO funding_rates VALUES (%s,%s,%s)
                    ON CONFLICT(symbol,at_ms) DO UPDATE SET rate=excluded.rate
                    WHERE funding_rates.rate=excluded.rate""",
                [(symbol, t, r) for t, r in sorted(rates.items())],
            )
            if c.rowcount != len(rates):
                raise Rejected("资金费历史记录冲突")
            return c.rowcount

    def audit(
        self,
        symbol: str,
        kind: str,
        interval: int,
        start: int,
        end: int,
        missing: list,
        outcome: str,
        inserted: int,
    ):
        self.conn.execute(
            """INSERT INTO market_audit(at_ms,symbol,kind,interval_ms,start_ms,end_ms,missing,outcome,inserted)
             VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (now_ms(), symbol, kind, interval, start, end, Jsonb(missing), outcome, inserted),
        )

    def event(self, channel: str, status: str, detail: str):
        self.conn.execute(
            "INSERT INTO feed_events(at_ms,stream,status,detail) VALUES (%s,%s,%s,%s)",
            (now_ms(), channel, status, detail),
        )

    def snapshot(self, at_ms: int, category: str, body: dict):
        self.conn.execute(
            "INSERT INTO snapshots(at_ms,category,payload) VALUES (%s,%s,%s)",
            (at_ms, category, Jsonb(body)),
        )
