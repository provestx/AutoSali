"""公开数据质量巡检。公告标题仅作排查线索，不把未命中当成交易许可。"""

import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import httpx

from .collector import DownloadReader, Pacer, backfill, capture_catalog
from .market import DAY, HOUR, order_book
from .okx.account import preflight
from .okx.reviews import lookup, quarantined
from .okx.wire import DemoKeys, Endpoint, Reader, Rejected, objects, single, timestamp
from .store import MarketStore, database
from .strategy import Hourly
from .universe import Liquidity, Pool, turnover7

SCORE_HISTORY = 240


def scoreable(symbol, history):
    # 仅判断单币指标能否预热。相对强弱的数值在名单确定后才用币池中位数计算。
    if len(history) != SCORE_HISTORY:
        return False
    engine = Hourly(symbol)
    for candle in history:
        score = engine.update(candle, Decimal(0))
    return score is not None


def notices(reader: Reader, as_of: int, pages: int = 12) -> list[dict]:
    collected = {}
    last_page = None
    for idx in range(1, pages + 1):
        page = single(
            reader.get(Endpoint.ANNOUNCEMENTS, annType="announcements-delistings", page=str(idx))
        )
        count = int(page["totalPage"])
        if not 1 <= count <= pages or last_page is not None and count != last_page:
            raise Rejected("公告页数变化或超过巡检范围")
        last_page = count
        entries = objects(page.get("details"))
        if not entries:
            raise Rejected("缺少公告页内容")
        for row in entries:
            at = timestamp(row.get("pTime"))
            if (
                row.get("annType") != "announcements-delistings"
                or not isinstance(row.get("title"), str)
                or not row["title"]
                or not isinstance(row.get("url"), str)
                or not row["url"].startswith("https://www.okx.com/help/")
            ):
                raise Rejected("公告字段不符，需复核")
            if row["url"] in collected or at > as_of:
                raise Rejected("公告分页重叠或内容已更新，请重新巡检")
            collected[row["url"]] = {"标题": row["title"], "公布时间": at, "链接": row["url"]}
        if idx >= int(page["totalPage"]):
            break
    return sorted(collected.values(), key=lambda r: r["公布时间"], reverse=True)


def notice_scopes(records: list[dict], symbols: list[str]):
    """只有原文复核匹配才能限定范围。标题命中仅追加隔离，不能解除全局暂停。"""
    details = []
    blocked = set()
    ambiguous = []
    for entry in records:
        review = lookup(entry)
        if review:
            affected = sorted(set(review["涉及合约"]).intersection(symbols))
            blocked.update(affected)
            details.append(
                entry
                | {
                    "范围": review["范围"],
                    "隔离合约": affected,
                    "状态": "已按合约隔离" if affected else "已核对，本次名单不受影响",
                }
            )
            continue
        title = entry["标题"]
        tokens = set(re.findall(r"(?<![A-Za-z0-9])[A-Z0-9]+(?![A-Za-z0-9])", title))
        derivative = bool(
            re.search(r"perpetual|swap|futures|migration|rebrand", title, re.IGNORECASE)
        )
        hits = set()
        for s in symbols:
            base = s.split("-")[0]
            if s in title or base + "USDT" in tokens or (derivative and base in tokens):
                hits.add(s)
        ambiguous.append(entry["链接"])
        blocked.update(hits)
        details.append(
            entry
            | {
                "范围": "影响范围未核实",
                "隔离合约": sorted(hits),
                "状态": "待复核",
            }
        )
    return blocked, ambiguous, details


def notice_review(records: list[dict], symbols: list[str]) -> tuple[set[str], list[str]]:
    blocked, ambiguous, _ = notice_scopes(records, symbols)
    return blocked, ambiguous


def notice_status(details):
    """摘要优先显示未核实的公告，完整范围保留在快照中。"""
    pending = [row for row in details if row["状态"] == "待复核"]
    row = (pending or details)[0]
    title = " ".join("".join(c if c.isprintable() else " " for c in row["标题"]).split())[:140]
    hits = row["隔离合约"]
    suffix = " · " + "、".join(hits[:5]) if hits else ""
    if len(hits) > 5:
        suffix += f" 等 {len(hits)} 个合约"
    return f"{row['状态']} · {row['范围']} · {title}{suffix}"


def survey(dsn: str, *, keys: DemoKeys | None = None, scoring: bool = False) -> dict:
    with database(dsn) as conn, httpx.Client(timeout=12) as http:
        store = MarketStore(conn)
        api = DownloadReader(http, Pacer())
        at, public = capture_catalog(api, store)
        entries = notices(api, at)
        blocked, unknown, details = notice_scopes(entries, list(public.products))
        blocked.update(quarantined(at).intersection(public.products))
        if not entries:
            raise Rejected("未收到公告清单")
        store.snapshot(
            at,
            "下架公告线索",
            {"公告": entries, "待复核": sorted(blocked), "未匹配": unknown, "复核详情": details},
        )
        review_status = notice_status(details)
        if scoring and keys is None and unknown:
            # 小时观察无法安全选池时，无需反复下载全池行情。
            summary = {
                "公开观察名单": [],
                "待核对来源": [
                    (r["链接"], r["公布时间"], r["标题"]) for r in details if r["状态"] == "待复核"
                ],
                "待复核公告": len(unknown),
                "公告状态": review_status,
                "隔离合约": sorted(blocked),
                "观察时刻": at,
                "下单": "禁止",
            }
            store.snapshot(at, "公开巡检", {"摘要": summary, "入围数据": {}, "排除": {}})
            return summary
        account = None
        if keys is not None:
            with httpx.Client(timeout=10) as private:
                account = preflight(Reader(private, keys), banned=frozenset(blocked))
        end = at // HOUR * HOUR
        start = end - (SCORE_HISTORY * HOUR if scoring else 7 * DAY)
        rejected = public.excluded.copy()
        eligible = {}
        for symbol, item in sorted(public.products.items()):
            if symbol in blocked:
                rejected[symbol] = "公告待复核"
                continue
            if account and symbol not in account.catalog.products:
                rejected[symbol] = account.catalog.excluded.get(symbol, "不在逐仓账户交集内")
                continue
            if account:
                other = account.catalog.products[symbol]
                if (other.contract_value, other.tick, other.lot, other.minimum) != (
                    item.contract_value,
                    item.tick,
                    item.lot,
                    item.minimum,
                ):
                    rejected[symbol] = "采集期间规格发生变化"
                    continue
            if item.listed_ms > start:
                rejected[symbol] = "上市历史不足" if scoring else "上市不足七日"
                continue
            result = backfill(api, store, symbol, "1H", start, end)
            if result.outcome != "完整":
                rejected[symbol] = result.outcome
                continue
            history = store.read(symbol, "trade", HOUR, start, end)
            if scoring and not scoreable(symbol, history):
                rejected[symbol] = "成交额或波动历史不足以计算小时评分"
                continue
            eligible[symbol] = turnover7(history[-168:], end)

        def observe(symbol):
            try:
                return order_book(api, symbol)
            except (httpx.HTTPError, ValueError, ArithmeticError):
                return None

        with ThreadPoolExecutor(max_workers=3) as pool:
            books = list(pool.map(observe, eligible))
        event = api.sync()
        raw = {}
        candidates = []
        for symbol, book in zip(eligible, books, strict=True):
            if not book or not at - 30000 <= book.at_ms <= event or eligible[symbol] <= 0:
                rejected[symbol] = "未能核实盘口、时间或成交额"
                continue
            row = Liquidity(
                symbol,
                book.at_ms,
                eligible[symbol],
                book.spread,
                book.depth(public.products[symbol].contract_value),
                Decimal(1),
            )
            candidates.append(row)
            raw[symbol] = {
                "盘口时间": book.at_ms,
                "中位日成交额": str(row.turnover),
                "相对价差": str(row.spread),
                "五档深度": str(row.depth),
                "买盘": [[str(p), str(q)] for p, q in book.bids],
                "卖盘": [[str(p), str(q)] for p, q in book.asks],
            }
        members = list(Pool(0, ()).refresh(event, candidates, confirmations=1).members)
        summary = {
            "观察时刻": event,
            "小时线截至": end,
            "公开初筛": len(public.products),
            "公告条数": len(entries),
            "公告状态": review_status,
            "待复核公告": len(unknown),
            "隔离合约": sorted(blocked),
            "公开数据齐备": len(candidates),
            "排除汇总": dict(Counter(rejected.values())),
            "公开观察名单": members,
            "空位": 30 - len(members),
            "账户验证": "未执行",
            "下单": "禁止",
        }
        if account:
            summary["模拟专户观察名单"] = summary.pop("公开观察名单")
            summary["账户交集数据齐备"] = summary.pop("公开数据齐备")
            summary["账户验证"] = "只读身份已核实"
            summary["持仓或挂单待核对"] = account.pending_review
        store.snapshot(
            event,
            "专户巡检" if account else "公开巡检",
            {"摘要": summary, "入围数据": raw, "排除": rejected},
        )
        return summary
