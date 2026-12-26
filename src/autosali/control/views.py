"""只导出管理端需要的字段，排除 UID、连接串、私有请求、账户快照和原始异常。"""

import gzip
import json
from functools import lru_cache
from pathlib import Path

from autosali.ledger.replay import report
from autosali.okx.wire import Rejected, now_ms
from autosali.risk.breaker import COOLDOWN
from autosali.store import MarketStore


def rows(raw: list[dict]) -> list[dict]:
    return [
        {
            "id": r["组别"],
            "net": float(r["净收益率"]),
            "drawdown": float(r["最大回撤"]),
            "trades": r["成交笔数"],
            "partial": r["部分成交笔数"],
            "locked": r["三级锁定"],
            "fees": float(r["手续费"]),
            "turnover": float(r["换手名义"]),
            "over": r["超限分钟"],
            "normal": float(r["正常预算峰值"]),
            "backup": float(r["兜底预算峰值"]),
        }
        for r in raw
    ]


def read_zip(path: Path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


@lru_cache(maxsize=4)
def research(folder: Path, period: str, version: int) -> dict:
    if not version:
        return {"period": period, "cases": [], "ranks": [], "start": 0, "end": 0}
    manifest = json.loads((folder / f"{period}.json").read_text())
    section = folder / period
    cases = rows(manifest["九组连续"])
    for group in cases:
        name = group["id"]
        if name not in ("A1", "A2", "A3", "B1", "B2", "B3", "C1", "C2", "C3"):
            raise Rejected("研究组别异常")
        details = read_zip(section / "连续" / (name + ".json.gz"))
        curve = details["五分钟权益"]
        stride = max(1, len(curve) // 200)
        selected = curve[:-1:stride] + [curve[-1]]
        group["curve"] = [{"at": at, "value": float(val)} for at, val in selected]
        group["orders"] = [
            {
                "at": o["时间"],
                "symbol": o["合约"],
                "side": "买入" if o["方向"] == "LONG" else "卖出",
                "reason": o["原因"],
                "qty": o["成交"],
                "price": o["价格"],
                "remaining": o["余仓"],
                "fee": o["手续费"],
                "id": o["编号"],
            }
            for o in details["委托与成交"][-120:]
        ]
        group["events"] = [
            {
                "at": e["时间"],
                "detail": ("已核实下架 · " + e["下架处置"])
                if "下架处置" in e
                else f"熔断等级 {e['前级']} → {e['当前']}",
            }
            for e in details["熔断"][-50:]
        ]
    raw = read_zip(section / "评分及原始候选.json.gz")
    stamp = max((r["at_ms"] for r in raw), default=0)
    ranks = [
        {
            "symbol": r["symbol"],
            "long": float(r["long"]),
            "short": float(r["short"]),
            "close": r["close"],
            "side": r["候选"] or 0,
        }
        for r in raw
        if r["at_ms"] == stamp
    ]
    ranks.sort(key=lambda r: (-max(r["long"], r["short"]), r["symbol"]))
    return {
        "period": period,
        "cases": cases,
        "ranks": ranks,
        "start": manifest["起点"],
        "end": manifest["终点"],
    }


def snapshot(store: MarketStore, folder: Path, book=None) -> dict:
    conn = store.conn
    stamp = now_ms()
    studies = []
    for period in ("前段", "保留期"):
        summary = folder / f"{period}.json"
        studies.append(
            research(folder, period, summary.stat().st_mtime_ns if summary.is_file() else 0)
        )
    market = conn.execute("""SELECT at_ms,payload FROM snapshots WHERE category='行情心跳'
                         ORDER BY at_ms DESC,id DESC LIMIT 1""").fetchone()
    latest = conn.execute("""SELECT status,at_ms FROM feed_events WHERE stream='market'
                            ORDER BY at_ms DESC,id DESC LIMIT 1""").fetchone()
    active = bool(
        market
        and market[1].get("行情检查") == "已收到全部频道"
        and not market[1].get("标记价停更")
        and 0 <= stamp - market[0] < 30000
        and (not latest or latest[1] < market[0])
    )
    events = [
        {"at": at, "detail": f"{label} · {status} · {message}"}
        for at, label, status, message in conn.execute(
            "SELECT at_ms,stream,status,detail FROM feed_events ORDER BY id DESC LIMIT 30"
        )
    ]
    audit = [
        {"at": at, "detail": f"{action} · {result}"}
        for at, action, result in conn.execute(
            "SELECT at_ms,action,outcome FROM control_audit ORDER BY id DESC LIMIT 30"
        )
    ]
    alerts = [
        {"at": at, "detail": event}
        for at, event in conn.execute(
            "SELECT at_ms,event FROM alerts WHERE state='open' ORDER BY id DESC LIMIT 30"
        )
    ]
    versions = [
        {"id": key, "kind": kind, "at": at, "parent": parent, "params": config}
        for key, kind, at, parent, config in conn.execute(
            "SELECT id,kind,created_ms,parent,params FROM research_versions ORDER BY id DESC LIMIT 80"
        )
    ]
    job = conn.execute(
        "SELECT id,state,result FROM research_jobs ORDER BY id DESC LIMIT 1"
    ).fetchone()
    positions = []
    pending = []
    if book:
        for name, p in book.positions.items():
            positions.append(
                {
                    "symbol": name,
                    "side": "多" if p.side == 1 else "空",
                    "qty": str(p.quantity),
                    "price": str(p.average),
                    "version": p.version,
                    "stop": str(p.normal),
                    "backup": str(p.backup),
                    "protected": book.protected(p),
                    "added": str(p.added),
                }
            )
        for o in book.orders.values():
            if o.pending:
                pending.append(
                    {
                        "symbol": o.symbol,
                        "qty": str(o.quantity),
                        "reduce": o.reduce_only,
                        "id": o.client_id,
                    }
                )
    cooldown = (
        (book.breaker.started_ms + COOLDOWN[book.breaker.level])
        if book and book.breaker.level
        else 0
    )
    return {
        "schema": 1,
        "mode": "offline",
        "orderAccess": False,
        "accountVerified": False,
        "at": stamp,
        "marketAt": market[0] if market else 0,
        "marketOnline": active,
        "marks": market[1]["标记价"] if market else {},
        "studies": studies,
        "positions": positions,
        "pending": pending,
        "versions": versions,
        "events": sorted(events + audit, key=lambda r: -r["at"]),
        "alerts": alerts,
        "level": book.breaker.level if book else None,
        "cooldown": cooldown,
        "timeline": [{"at": e["相对毫秒"], "detail": e["事件"]} for e in report()["多仓"]],
        "jobId": job[0] if job else None,
        "jobState": job[1] if job else None,
        "comparisons": rows(job[2]) if job and job[2] else [],
    }
