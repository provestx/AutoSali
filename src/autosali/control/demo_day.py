"""北京时间落账日的只读导出。与会话选择器的最近 100 项上限无关。"""

from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from autosali.settings import Rejected

from . import demo_research as research
from . import trade_timeline

ZONE = ZoneInfo("Asia/Shanghai")


def _scope(start, cursor, now):
    if type(start) is not int or not 0 < start <= now:
        raise Rejected("导出日期无效")
    midnight = datetime.fromtimestamp(start // 1000, ZONE)
    if start % 1000 or midnight.hour or midnight.minute or midnight.second:
        raise Rejected("须选择北京时间自然日")
    end = int((midnight + timedelta(days=1)).timestamp()) * 1000
    if not cursor:
        return end, min(now, end - 1), None, None
    if set(cursor) != {"through", "before", "at"} or any(
        type(v) is not int for v in cursor.values()
    ):
        raise Rejected("日导出游标异常")
    cutoff, through, before = cursor["at"], cursor["through"], cursor["before"]
    if not start <= cutoff < end or cutoff > now or not 0 < before <= through < 2**63 - 1:
        raise Rejected("日导出范围无效")
    return end, cutoff, through, before


def export_day(conn, start, cursor, now, validate, session_pattern, *, scope=None):
    end, cutoff, through, before = _scope(start, cursor, now)
    # 只含本机与官方模拟记录，按首次落账去重跨会话重放的同合约同成交。
    # 冻结最大已提交事件 ID，即使后续写入同一毫秒也不会混入翻页。
    total = None
    if through is None:
        through, total = conn.execute(
            """SELECT max(id),count(*) FILTER (WHERE %s::text[] IS NULL
                   OR payload->>'sessionId'=ANY(%s::text[])) FROM snapshots
               WHERE category='demo_events' AND at_ms BETWEEN %s AND %s
               AND payload->>'source' IS DISTINCT FROM 'fixture' """,
            (scope, scope, start, cutoff),
        ).fetchone()
        if through is None or not total:
            return None
        before = through + 1
    rows = conn.execute(
        """WITH trades AS (
           SELECT min(id) FILTER (WHERE %s::text[] IS NULL OR payload->>'sessionId'=ANY(%s::text[]))
              AS first_id, count(DISTINCT (
             payload->>'ordId',payload->>'side',payload->>'fillTime',payload->>'fillSz',
             payload->>'fillPx',payload->>'fee',payload->>'feeCcy',payload->>'fillPnl',
             coalesce(payload->>'environment','demo'),coalesce(payload->>'x-simulated-trading','1'),
             coalesce(payload->>'mode','demo'),payload->>'dataSource'
           )) AS variants, count(*) FILTER (WHERE %s::text[] IS NULL
                OR payload->>'sessionId'=ANY(%s::text[])) AS copies
           FROM snapshots WHERE category='demo_events' AND at_ms BETWEEN %s AND %s
             AND id<=%s AND payload->>'source'='okx_demo' AND payload->>'kind'='fill'
           GROUP BY payload->>'instId',payload->>'tradeId')
           SELECT id,at_ms,payload,variants,copies FROM snapshots LEFT JOIN trades ON id=first_id
             WHERE category='demo_events' AND at_ms BETWEEN %s AND %s AND id<%s
             AND payload->>'source' IS DISTINCT FROM 'fixture'
             AND (%s::text[] IS NULL OR payload->>'sessionId'=ANY(%s::text[]))
             AND (payload->>'kind' IS DISTINCT FROM 'fill'
                OR payload->>'source' IS DISTINCT FROM 'okx_demo' OR first_id IS NOT NULL)
             ORDER BY id DESC LIMIT %s""",
        (
            scope,
            scope,
            scope,
            scope,
            start,
            cutoff,
            through,
            start,
            cutoff,
            before,
            scope,
            scope,
            research.EXPORT_PAGE + 1,
        ),
    ).fetchall()
    if not rows:
        raise Rejected("日导出记录不完整")
    page, groups = [], defaultdict(list)
    duplicates = 0
    for key, at, row, variants, copies in rows[: research.EXPORT_PAGE]:
        kind, source, sid = row.get("kind"), row.get("source"), row.get("sessionId")
        if (
            not isinstance(sid, str)
            or not session_pattern.fullmatch(sid)
            or row.get("environment", "demo") != "demo"
            or (kind != "forecast" and row.get("mode", "demo") not in ("demo", "okx_demo"))
            or row.get("x-simulated-trading", "1") != "1"
            or row.get("dataSource") == "fixture"
            or not (
                (
                    source == "local"
                    and kind in ("decision", "order", "risk", "error", "session", "protection")
                )
                or (source == "local" and research.forecast_origin(row))
                or (source == "okx_demo" and kind in ("account", "order", "fill", "protection"))
            )
        ):
            raise Rejected("日导出记录来源异常")
        if variants and variants != 1:
            raise Rejected("重复成交记录冲突，待核实")
        duplicates += (copies or 1) - 1
        validate(key, at, row)
        page.append((key, at, row))
        groups[sid].append(page[-1])
    for sid, items in groups.items():
        trade_timeline.link(conn, sid, items, through)
    result = research.export_page(conn, page, through, cutoff, len(rows) > len(page))
    result.update(
        sessionId=research.stable_id("day", start),
        dayStart=start,
        dayEnd=end,
        duplicates=duplicates,
        recordedCount=total,
    )
    return result
