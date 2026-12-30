"""正式观察的匿名公开 GET。只使用官方 UTC，历史实收和预测时钟分开。"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from decimal import Decimal, localcontext
from itertools import pairwise
from math import fsum
from threading import Lock

import httpx

from .abi.contracts import symbols
from .abi.cross_section import _EXACT, FundingCalendar, HistoryPlan, exclusion
from .abi.forecast_group import REVIEW
from .abi.group_host import history_pin
from .abi.market_batch import FeeRead
from .abi.market_input import FREEZE, MINUTE
from .abi.public_funding import current_funding, history_funding
from .abi.public_minutes import PAGE, normalize_page
from .market_universe import SPEC, _catalog, _spec
from .okx.demo_clock import ExchangeTime, ticks
from .okx.notices import banned_at
from .okx.reviews import quarantined
from .okx.wire import ORIGIN, Endpoint, now_ms, single, timestamp
from .settings import Rejected
from .updates.payload import decode, require, sha

STEP = REVIEW.step
HOUR = 60 * MINUTE
PLAN = HistoryPlan(REVIEW, 1440, 1368, 61, 10_000_000, HOUR, 24 * HOUR, 9 * HOUR, 95, 95, 8)
LENGTH = PLAN.minutes + max(PLAN.depths) * STEP // MINUTE
TIME = Endpoint.TIME.value
CATALOG = Endpoint.PUBLIC.value
HISTORY = Endpoint.CANDLES.value
RECENT = Endpoint.RECENT.value
FEES = Endpoint.FUNDING.value
CURRENT = "public/funding-rate"
# OKX 公开上限分别为 10、20、20、40、10、10 次/2秒，使用全局间隔留余量。
PACE = {TIME: 225, CATALOG: 140, HISTORY: 140, RECENT: 60, FEES: 220, CURRENT: 230}


def _fault(reason, **_):
    return Rejected("交易所校时异常 " + reason)


class Public:
    def __init__(self, stop):
        self.stop = stop
        self.client = httpx.Client(timeout=4, trust_env=False, follow_redirects=False)
        self.time = ExchangeTime(now_ms, _fault)
        self.sync_lock = Lock()
        self.locks = {route: Lock() for route in PACE}
        self.next = {}
        self.workers = ThreadPoolExecutor(max_workers=8, thread_name_prefix="flow-public")

    def close(self):
        self.workers.shutdown(wait=True, cancel_futures=True)
        self.client.close()

    def clock(self):
        clock = self.time
        return clock.now(), clock.anchor.uncertainty

    def sync(self, force=False):
        with self.sync_lock:
            anchor = self.time.anchor
            if not force and anchor and ticks() - anchor.midpoint < 39_000:
                return self.clock()
            fresh = self.time.snapshot()
            fresh.valid = False
            fresh.sync(lambda: timestamp(single(self._get(TIME, {}))["ts"]))
            self.time = fresh
            return self.clock()

    def wait(self, ms):
        require(not self.stop.wait(max(0, ms) / 1000), "行情采集已停止")

    def until(self, earliest):
        while True:
            now, u = self.sync()
            if now - u >= earliest:
                return
            self.wait(min(15000, earliest - now + u + 1))

    def _get(self, route, query):
        with self.locks[route]:
            self.wait(self.next.get(route, 0) - ticks())
            self.next[route] = ticks() + PACE[route]
        try:
            resp = self.client.get(
                ORIGIN + "/api/v5/" + route,
                params=query,
                headers={"Cache-Control": "no-cache,no-store", "Pragma": "no-cache"},
            )
        except httpx.HTTPError:
            raise Rejected("匿名行情网络错误 " + route) from None
        if route != TIME:
            at, u = self.clock()
        require(len(resp.content) <= 8 * 1024**2, "公开回包超限")
        doc = decode(resp.content) if resp.status_code == 200 else {}
        require(type(doc) is dict, "公开响应格式异常")
        code = doc.get("code", "")
        if resp.status_code == 429 or code in ("50011", "50040"):
            with self.locks[route]:
                self.next[route] = ticks() + 2200
            raise Rejected("公开行情限频 " + route)
        require(
            resp.status_code == 200
            and code == "0"
            and type(doc.get("data")) is list
            and 0 < len(doc["data"]) <= 8192,
            "公开响应为空或失败 " + route,
        )
        return doc["data"] if route == TIME else (doc["data"], at, u)

    def get(self, route, **query):
        require(route in PACE and route != TIME, "非公开行情路径")
        self.sync()
        return self._get(route, query)

    def batch(self, fn, items, deadline, *, attempts=3, progress=None):
        """分批提交，若干币失败时先完成其他币。保留分币错误，不默许缺失。"""
        pending = dict.fromkeys(items)
        result, errors = {}, {}

        def task(key):
            now, u = self.sync()
            require(now + u + PACE[HISTORY] < deadline, "行情采集截止")
            return fn(key)

        for i in range(attempts):
            if not pending or self.stop.is_set() or self.sync()[0] >= deadline:
                break
            if i:
                self.wait(500 * i)
            jobs = {self.workers.submit(task, k): k for k in pending}
            for future in as_completed(jobs):
                key = jobs[future]
                try:
                    result[key] = future.result()
                except (ValueError, KeyError, TypeError, ArithmeticError, IndexError) as e:
                    errors[key] = str(e) if isinstance(e, Rejected) else "行情字段异常"
                else:
                    pending.pop(key)
                    errors.pop(key, None)
                    if progress:
                        progress(len(result))
        return result, {k: errors.get(k, "采集未完成") for k in pending}

    def catalog(self, t):
        rows, at, u = self.get(CATALOG, instType="SWAP")
        doc = {
            "source": "okx-public",
            "code": "0",
            "data": rows,
            "received_ms": at,
            "uncertainty_ms": u,
            "ready_ms": self.clock()[0],
        }
        entries, _ = _catalog(doc, "okx-public", t)
        blocked = banned_at(t - FREEZE) | quarantined(t - FREEZE)
        out = {}
        for k, v in sorted(entries.items()):
            if not k.endswith("-USDT-SWAP") or k.startswith(("TEST", "BNB-")) or k in blocked:
                continue
            # 固定算子域为加密资产，不将股票、商品、测试或到期合约送入截面。
            if (
                v.get("instCategory") in ("2", "3", "4", "5", "6")
                or v.get("state") in ("suspend", "test", "preopen")
                or v.get("ruleType") == "pre_market"
            ):
                continue
            if v.get("expTime"):
                timestamp(v["expTime"])
                continue
            if timestamp(v.get("listTime")) > t - (PLAN.minutes + 1) * MINUTE:
                continue
            out[k] = dict(zip(SPEC, _spec(v, t), strict=True))
        symbols(tuple(out))
        return out

    def bars(self, spec, after, count, *, recent=False):
        name = spec["instId"]
        require(1 <= count <= PAGE, "行情长度异常")
        rows, at, u = self.get(
            RECENT if recent else HISTORY, instId=name, bar="1m", after=str(after), limit=str(count)
        )
        require(
            len(rows) == count
            and rows[0][0] == str(after - MINUTE)
            and rows[-1][0] == str(after - count * MINUTE),
            "公开分钟页缺行或未到达",
        )
        return normalize_page(name, rows, spec=spec, received_ms=at, uncertainty_ms=u)

    def current(self):
        rows, at, u = self.get(CURRENT, instId="ANY")
        fees = {}
        seen = set()
        for r in rows:
            name = r["instId"]
            require(name not in seen, "当前费率合约重复")
            seen.add(name)
            if name.endswith("-USDT-SWAP"):
                try:
                    f = current_funding(r, name, received_ms=at, uncertainty_ms=u)
                    if at + u - f.exchange_ms <= MINUTE:
                        fees[name] = f
                except Rejected:
                    continue  # 时钟不明、字段未知的币不提供当前成本。
        return fees

    def history(self, name, after, limit):
        rows, at, u = self.get(FEES, instId=name, after=str(after), limit=str(limit))
        fees = [history_funding(row, name, received_ms=at, uncertainty_ms=u) for row in rows]
        stamps = [f.funding_ms for f in fees]
        require(
            len(fees) <= limit
            and stamps == sorted(set(stamps), reverse=True)
            and stamps[0] < after
            and all(k % HOUR == 0 for k in stamps),
            "历史资金费请求边界或顺序异常",
        )
        return fees


class Book:
    """按原合约规格复用已确认页，禁止同一时刻出现不同原件。"""

    def __init__(self, feed):
        self.feed = feed
        self.cache = {}
        self.specs = {}
        self.edges = {}
        self.listings = {}
        self.conflicts = {}

    def prepare(self, t, catalog):
        self.first = t - (LENGTH + 1) * MINUTE
        self.end = t - MINUTE
        self.names = tuple(catalog)
        old = self.cache
        self.cache = {}
        self.prefix = {}
        for name, spec in catalog.items():
            if self.specs.get(name) != spec:
                self.conflicts.pop(name, None)
                history = {}
            else:
                history = {k: v for k, v in old[name].items() if k >= self.first}
            self.cache[name] = history
            listed = int(spec["listTime"])
            self.prefix[name] = max(0, (listed - self.first + MINUTE - 1) // MINUTE)
        self.specs = catalog

    def _insert(self, k, bars):
        history = self.cache[k]
        for bar in bars:
            previous = history.setdefault(bar.open_ms, bar)
            if not previous._same_trade(bar):
                self.conflicts[k] = max(self.conflicts.get(k, 0), bar.open_ms)
                raise Rejected("已确认分钟线发生修正")

    def warm(self, name):
        # 全池按同一个时间边界预热，最后一页在 T−60s 后单独收取。
        history = self.cache[name]
        start = self.first + self.prefix[name] * MINUTE
        end = self.warm_end
        for right in range(end, start, -PAGE * MINUTE):
            left = max(start, right - PAGE * MINUTE)
            missing = [k for k in range(left, right, MINUTE) if k not in history]
            if not missing:
                continue
            require(self.feed.sync()[0] < self.end - 20_000, "预热已到补尾窗口")
            bars = self.feed.bars(
                self.specs[name], missing[-1] + MINUTE, 1 + (missing[-1] - missing[0]) // MINUTE
            )
            self._insert(name, bars)

    def tail(self, name):
        length = (self.end - self.warm_end) // MINUTE
        self._insert(name, self.feed.bars(self.specs[name], self.end, length + 1, recent=True))
        require(self.conflicts.get(name, 0) < self.first, "已确认分钟线冲突")
        prefix = self.prefix[name]
        history = self.cache[name]
        bars = [history[k] for k in range(self.first + prefix * MINUTE, self.end, MINUTE)]
        day = bars[-PLAN.minutes :]
        require(
            len(day) == PLAN.minutes
            and max(r.available_ms for r in bars) <= self.end + MINUTE - FREEZE,
            "分钟线不全或迟到",
        )
        with localcontext(_EXACT):
            why = exclusion(
                PLAN,
                sum(r.contracts > 0 for r in day),
                all(r.contracts > 0 for r in day[-PLAN.active_suffix :]),
                sum(r.quote_volume for r in day),
            )
        series = ((0.0,) * 7,) * prefix + tuple(
            (
                float(b.open),
                float(b.high),
                float(b.low),
                float(b.close),
                float(b.contracts),
                float(b.quote_volume),
                1.0,
            )
            for b in bars
        )
        return (
            series,
            why,
            fsum(b[5] for b in series[-15:]),
            bars[-1].received_ms,
            bars[-1].uncertainty_ms,
        )

    def notice(self, fees, t):
        # 只从公开预告取独立相邻边，保留覆盖窗口内的变频信息。
        for k, f in fees.items():
            edges = self.edges.setdefault(k, {})
            for x in tuple(edges):
                if x < t - 36 * HOUR:
                    del edges[x]
            for a, b in ((f.previous_funding_ms, f.funding_ms), (f.funding_ms, f.next_funding_ms)):
                if a and (a not in edges or edges[a][0] != b):
                    edges[a] = [b, f.received_ms, f.uncertainty_ms]

    def funding(self, name):
        t = self.end + MINUTE
        start, end = t - 25 * HOUR, t - HOUR
        edges = dict(self.edges.get(name, {}))
        # 独立查询受检窗口之前的四笔，只允许三个等长小时周期。不能用待验值倒推日历。
        listed = int(self.specs[name]["listTime"])
        root = max(start, listed - 1)
        crossing = [k for k, v in edges.items() if k <= root < v[0]]
        stamps = []
        stable = False
        stride = None
        expected = []
        if crossing:
            cursor = max(crossing)
        elif listed > start:
            # 独立预告必须在上市后、首个可能结算整点前实收，不按未来间隔回填。
            first_hour = ((listed + HOUR - 1) // HOUR) * HOUR
            announced = [
                (at, k)
                for k, (_, at, u) in edges.items()
                if listed <= at - u and at + u < min(first_hour, k)
            ]
            require(announced, "新币缺少上市首笔独立结算预告")
            cursor = min(announced)[1]
            if cursor <= end:
                expected.append(cursor)
        else:
            prior = self.feed.history(name, start + 1, 4)
            dates = tuple(f.funding_ms for f in prior)
            cursor = dates[0]
            stride = dates[0] - dates[1] if len(dates) == 4 else None
            stable = (
                stride in (HOUR, 2 * HOUR, 4 * HOUR, 8 * HOUR)
                and all(a - b == stride for a, b in pairwise(dates))
                and cursor + stride > start
            )
            stamps.append((prior[0].received_ms, prior[0].uncertainty_ms))
        while cursor <= end:
            edge = edges.get(cursor)
            if edge is None:
                require(stable, "缺少独立结算日历")
                following = cursor + stride
            else:
                following, at, u = edge
                stamps.append((at, u))
                stable = False
            require(
                following % HOUR == 0
                and following - cursor in (HOUR, 2 * HOUR, 4 * HOUR, 8 * HOUR)
                and not any(cursor < k < following for k in edges),
                "结算日历冲突",
            )
            if start < following <= end:
                expected.append(following)
            cursor = following
        anchor = self.feed.clock()[0]
        require(expected and expected[0] >= listed, "独立结算日历不全")
        at, u = max(stamps)
        cal = FundingCalendar(name, start, end, tuple(expected), at, anchor, u)
        actual = self.feed.history(name, end + 1, 32)
        reads = tuple(
            FeeRead(f, self.feed.clock()[0]) for f in actual if start < f.funding_ms <= end
        )
        require(
            tuple(sorted(x.value.funding_ms for x in reads)) == cal.expected_ms,
            "资金费结算缺失或日历不符",
        )
        return reads, cal

    def packet(self, t, tails, fees):
        names = self.names
        ranks = tuple(k for k in names if tails[k][1] is None)
        require(len(ranks) >= 4 and "BTC-USDT-SWAP" in ranks, "排名母集缺少基准或不足四币")
        absent = [k for k in ranks if k not in fees]
        require(not absent, "独立结算或实收缺失 " + ",".join(absent[:3]))
        rows = {k: tails[k][0] for k in names}
        funding = {k: fees[k][0] if k in fees else () for k in names}
        calendars = {k: fees[k][1] if k in fees else None for k in names}
        received = max(tails[k][3] for k in names)
        ready, u = self.feed.clock()
        margin = max(u, *(tails[k][4] for k in names))
        require(
            self.end <= received - margin <= received <= ready and ready + margin <= t - FREEZE,
            "整组行情实收或冻结迟到",
        )
        proof = {
            "expected_history": history_pin(t, names, self.prefix, calendars),
            "expected_keys": sha("".join(f"{t},{k}\n" for k in ranks).encode()),
        }
        data = {
            "plan": PLAN,
            "target_ms": t,
            "expected_ids": names,
            "open_ms": tuple(range(self.first, self.end, MINUTE)),
            "rows": rows,
            "prior_unavailable": self.prefix,
            "funding": funding,
            "calendars": calendars,
            "received_ms": received,
            "ready_ms": ready,
            "uncertainty_ms": margin,
        }
        return data, proof, ranks, {k: tails[k][2] for k in ranks}


def costs(current, ranked, t):
    out = {}
    for name in ranked:
        f = current.get(name)
        if not f or f.funding_ms < t or t - f.exchange_ms > MINUTE or f.available_ms > t:
            continue
        if f.funding_ms > t + STEP:
            out[name] = Decimal(0)
        elif f.min_funding_rate is not None and f.next_funding_ms > t + STEP:
            out[name] = max(abs(f.min_funding_rate), abs(f.max_funding_rate)) * 10000
    return out
