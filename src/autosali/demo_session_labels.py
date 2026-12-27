"""在独立公开查询中补齐成熟的方向标签。绝不使用成交、费用或账户盈亏生成标签。"""

import httpx

from . import demo_session_a13 as a13
from .demo_session_journal import EVENTS
from .market import DAY, HOUR, candle
from .okx.contracts import identifier
from .okx.wire import Endpoint, Reader, Rejected, check_symbol, now_ms
from .store import MarketStore

LABELS = "demo_labels"


def _public_hours(symbol, start, end):
    """只请求公开历史成交小时线。无私有凭证、备用站点或用户输入的请求路径。"""
    with httpx.Client(timeout=5) as client:
        reader = Reader(client)
        if reader.sync() < end:
            raise Rejected("公开目标期尚未结束")
        rows = reader.get(Endpoint.CANDLES, instId=symbol, bar="1H", after=str(end), limit="24")
        bars = [candle(row, symbol, HOUR) for row in rows]
        return sorted(bars, key=lambda bar: bar.start_ms)


def _target(store: MarketStore, decision: dict, at: int) -> dict:
    symbol = check_symbol(decision["instId"])
    start = decision["targetStart"]
    end = decision["targetEnd"]
    if (
        type(start) is not int
        or type(end) is not int
        or start <= 0
        or start % DAY
        or start + DAY != end
        or at < end
        or decision["signalAt"] != start
    ):
        raise Rejected("目标期尚未结束或与预测契约不符")
    existing = store.read(symbol, "trade", HOUR, start, end)
    bars = existing if len(existing) == 24 else _public_hours(symbol, start, end)
    if len(bars) != 24 or any(
        bar.symbol != symbol
        or bar.interval_ms != HOUR
        or not bar.confirmed
        or bar.start_ms != start + index * HOUR
        or bar.quote_volume <= 0
        for index, bar in enumerate(bars)
    ):
        raise Rejected("缺少完整已确认的公开成交行情，标签待核实")
    if bars is not existing:
        # 共用存储拒绝覆盖已确认的冲突历史。导出端可从这 24 根原始小时线独立复核。
        at = now_ms()
        store.write(bars, "trade", at)
    receipts = store.conn.execute(
        """SELECT start_ms,received_ms FROM bars WHERE symbol=%s AND kind='trade'
           AND interval_ms=%s AND start_ms>=%s AND start_ms<%s AND confirmed
           AND received_ms>=start_ms+interval_ms AND received_ms<=%s ORDER BY start_ms""",
        (symbol, HOUR, start, end, at),
    ).fetchall()
    if [item[0] for item in receipts] != list(range(start, end, HOUR)):
        raise Rejected("真实行情尚未收齐或接收时刻异常，不能生成方向标签")
    # 仅为 OKX 本地原始公开小时线及其采集时刻的摘要，不代填独立见证。
    evidence = [
        [
            bar.start_ms,
            *(format(x, "f") for x in (bar.open, bar.high, bar.low, bar.close, bar.quote_volume)),
            received,
        ]
        for bar, (_, received) in zip(bars, receipts, strict=True)
    ]
    return {
        "source": "okx_public_history_candles_1H",
        "kind": "direction_24h",
        "predictionId": identifier(decision["predictionId"]),
        "predictionKind": decision["predictionKind"],
        "instId": symbol,
        "targetStart": start,
        "targetEnd": end,
        "targetOpen": format(bars[0].open, "f"),
        "targetClose": format(bars[-1].close, "f"),
        "availableAt": max(item[1] for item in receipts),
        "hours": len(evidence),
        "publicBarsSha256": a13.digest(evidence),
        "labelUp": bars[-1].close > bars[0].open,
    }


def mature_labels(conn) -> int:
    """限量处理到期预测。按预测编号幂等追加标签，缺口和断线留待下一轮。"""
    at = now_ms()
    rows = conn.execute(
        """SELECT DISTINCT ON (payload->>'predictionId') payload, at_ms FROM snapshots d
           WHERE category=%s AND payload->>'kind'='decision'
           AND payload->>'source'='local' AND payload ? 'predictionId'
           AND payload->>'dataSource' IN ('provmo_holdout24','okx_public_history_candles_1H')
           AND payload->>'predictionKind' IN ('prospective','late','historical_replay')
           AND jsonb_typeof(payload->'targetEnd')='number'
           AND payload->'targetEnd' <= to_jsonb(%s::bigint)
           AND NOT EXISTS (SELECT 1 FROM snapshots l WHERE l.category=%s
                           AND l.payload->>'predictionId'=d.payload->>'predictionId')
           ORDER BY payload->>'predictionId', id LIMIT 4""",
        (EVENTS, at, LABELS),
    ).fetchall()
    store = MarketStore(conn)
    count = 0
    for decision, logged in rows:
        try:
            decision["predictionKind"] = a13.timing(decision, logged)
            label = _target(store, decision, at)
        except (KeyError, ValueError, ArithmeticError, TypeError, OSError, httpx.HTTPError):
            continue
        with conn.transaction():
            conn.execute(
                "SELECT pg_advisory_xact_lock(%s,hashtext(%s))", (5736156, label["predictionId"])
            )
            if conn.execute(
                """SELECT 1 FROM snapshots WHERE category=%s AND payload->>'predictionId'=%s""",
                (LABELS, label["predictionId"]),
            ).fetchone():
                continue
            appended = now_ms()
            if appended < label["availableAt"]:
                continue
            label["a13"] = a13.check(label, appended)
            store.snapshot(appended, LABELS, label)
            count += 1
    return count
