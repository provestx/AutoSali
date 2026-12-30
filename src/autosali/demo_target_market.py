"""宿主持有的公开行情适配。模拟专户和公开市场分别核验，行情预热不阻塞保护轮询。"""

import json
import re
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import nullcontext
from decimal import Decimal
from functools import partial
from threading import Event, Thread

from .demo_candle_cache import PAGE, Pages
from .okx.features import BATCH, INTERVAL
from .okx.wire import Endpoint, check_symbol, number
from .settings import Rejected
from .updates.payload import require, sha
from .updates.research_replay import BTC, ETH, MINUTE
from .updates.streaming import Prefix, month_start
from .updates.targets import META, instrument

BAD = "目标合约规格、公开行情或时间未核实"
OHLCV = ("open", "high", "low", "close", "volume")


class _DelayedPage(Rejected):
    """只标识可重读的页，不携带任何可用行情。"""

    def __init__(self, end, reason):
        super().__init__(reason)
        self.end = end


def _fetch(features, symbol, end, count, client):
    require(0 < count <= PAGE, BAD)
    try:
        rows = features._get(
            Endpoint.CANDLES,
            {"instId": check_symbol(symbol), "bar": "1m", "after": str(end), "limit": str(count)},
            **({"client": client} if client is not None else {}),
        )
    except ValueError as exc:
        if getattr(exc, "kind", "") in ("network", "timeout"):
            raise _DelayedPage(end, "分钟线读取超时或网络异常") from exc
        raise
    if isinstance(rows, list) and not rows:
        raise _DelayedPage(end, "分钟线尚未返回")
    return rows, features.account_clock()


def _validate(symbol, spec, rows, end, count, received):
    require(0 < count <= PAGE and len(rows) == count and received >= end, BAD)
    result = []
    if spec is not None:
        require(spec["instId"] == symbol, BAD)
        face, lot, tick = (Decimal(spec[k]) for k in ("ctVal", "lotSz", "tickSz"))
    for i, r in enumerate(reversed(rows)):
        t = end - (count - i) * MINUTE
        require(isinstance(r, list) and len(r) == 9 and r[0] == str(t), BAD)
        waiting = i == count - 1 and r[8] == "0"
        require(waiting or r[8] == "1", BAD)
        o, h, low, c = [number(x, positive=True) for x in r[1:5]]
        v = number(r[5])
        prices = tuple(map(float, (o, h, low, c)))
        volume = float(v)
        require(all(1e-18 <= x < 1e18 for x in prices), BAD)
        require(v == 0 or 1e-18 <= volume < 1e18, BAD)
        require(v > 0 or (symbol != BTC and v == 0 and o == h == low == c), BAD)
        if spec is not None:
            # OKX 永续量为张，基础币量是张数乘面值。所有价格和数量使用行情市场网格。
            require(
                v * face == number(r[6])
                and v % lot == 0
                and all(x % tick == 0 for x in (o, h, low, c)),
                BAD,
            )
        require(low <= min(o, c) and h >= max(o, c), BAD)
        if waiting:
            # 其余行、网格与最新行也须合法。未确认的页不进指标、缓存或冻结输入。
            raise _DelayedPage(end, "末根分钟线尚未确认")
        result.append(
            {
                "open_ms": t,
                "confirmed": True,
                "received_ms": received,
                **dict(zip(OHLCV, (*prices, volume), strict=True)),
            }
        )
    return result


def _stamp(features, bars):
    ready = features.account_clock()
    for row in bars:
        require(ready >= row["received_ms"], BAD)
        row["ready_ms"] = ready
    return bars


def market_rows(features, symbol, end, count, spec=None, *, client=None):
    data, received = _fetch(features, symbol, end, count, client)
    return _stamp(features, _validate(symbol, spec, data, end, count, received))


def _spec(row, symbol, start):
    require(
        row["instType"] == "SWAP"
        and row["ruleType"] == "normal"
        and row["expTime"] == ""
        and row["instFamily"] == row["uly"] == symbol[:-5]
        and re.fullmatch("[0-9]{13}", row["listTime"])
        and 0 < int(row["listTime"]) <= start,
        BAD,
    )
    spec = instrument({k: row[k] for k in META}, symbol)
    lot, minimum = Decimal(spec["lotSz"]), Decimal(spec["minSz"])
    require(minimum >= lot and minimum % lot == 0, BAD)
    require(symbol != BTC or Decimal(spec["ctVal"]) == Decimal("0.01"), BAD)
    return spec


def _unique(rows):
    names = {}
    for row in rows:
        if type(row) is dict and type(symbol := row.get("instId")) is str:
            names[symbol] = row if symbol not in names else None
    return names


def catalog(features, target):
    """仅绑定宿主实际取得的两份匿名清单。模拟权限及报价另由 three_market 核实。"""
    start = month_start(target)
    demo, public = features.demo_catalog, features.public_catalog
    times = (demo["received_ms"], public["received_ms"])
    require(target - 900000 <= min(times) <= max(times) <= target - 10000, "合约清单过期或迟到")
    left, right = _unique(demo["data"]), _unique(public["data"])
    eligible = {}
    # 参考行情有独立的匿名清单和规格要求，无须在专户获准开仓。
    for symbol in set(features.specs) | {BTC, ETH}:
        try:
            d = _spec(left[symbol], symbol, start)
            p = _spec(right[symbol], symbol, start)
            if Decimal(d["ctVal"]) == Decimal(p["ctVal"]):
                eligible[symbol] = (d, p)
        except (ValueError, KeyError, TypeError, ArithmeticError):
            continue
    require(BTC in eligible and ETH in eligible, "月度预测所需的 BTC 或 ETH 参考规格不完整")
    doc = {
        "schema": "provmo.okx.demo.catalog.v1",
        "environment": "okx-demo",
        "demo": demo,
        "market": public,
    }
    raw = json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return eligible, {"digest": sha(raw), "received": min(times)}


def _check_grid(row, spec):
    for key in OHLCV:
        if key in row:
            unit = Decimal(spec["lotSz" if key == "volume" else "tickSz"])
            require(Decimal(str(row[key])) % unit == 0, BAD)


def _reference(symbol, rows, count):
    fields = ("open_ms", "confirmed", "received_ms", "ready_ms", "close", "volume")
    return {"symbol": symbol, "bars": [{k: r[k] for k in fields} for r in rows[-count:]]}


def frozen_request(series, target, specs, refs):
    symbol = series.symbol
    rows = list(series.bars)
    state = series.freeze(target)
    require(all(r["volume"] > 0 for r in rows), BAD)
    _check_grid(rows[-1], specs[symbol][1])
    req = {
        "target_start_ms": target,
        "as_of_ms": target - 5000,
        "horizon_seconds": 900,
        "primary": {"symbol": symbol, "bars": rows},
        "secondary": None,
        "dual": None,
        "missing": [],
        "continuation": False,
    }
    if symbol != BTC:
        req.update(
            extrapolate=True,
            instrument=specs[symbol][0],
            btc_reference=_reference(BTC, refs[BTC], 37),
        )
        _check_grid(req["btc_reference"]["bars"][-1], specs[BTC][1])
        require(
            any(
                a["close"] != b["close"]
                for a, b in zip(rows[-37:], req["btc_reference"]["bars"], strict=True)
            ),
            "禁止把 BTC 行情复制到外推目标",
        )
    if symbol != ETH:
        req["secondary"] = _reference(ETH, refs[ETH], 31)
        _check_grid(req["secondary"]["bars"][-1], specs[ETH][1])
    return {"request": req, "prefix": state}


LOCAL = (ValueError, ArithmeticError, OSError, TypeError, KeyError)
REFERENCES = {BTC: 37, ETH: 31}


def _advance(features, client, series, pages, spec, last):
    # 同一合约最多一个在途页。先重放已核验块，再只查下一处缺口。
    symbol = series.symbol
    validate = partial(_validate, symbol, spec)
    cursor = series.next_open
    slot = (cursor - series.month) // (PAGE * MINUTE)
    start = series.month + slot * PAGE * MINUTE
    limit = min(last, start + PAGE * MINUTE)
    if cursor == start:
        bars = pages.read(slot, start, limit, features.account_clock(), validate)
        if bars:
            series.extend(symbol, _stamp(features, bars))
            return True
    count = (limit - cursor) // MINUTE
    raw, received = _fetch(features, symbol, limit, count, client)
    bars = _stamp(features, validate(raw, limit, count, received))
    series.extend(symbol, bars)
    if slot >= 0:
        pages.append(slot, start, cursor, received, raw)
    return False


class Market:
    """分批处理整份清单。先续已有仓和进度，再轮转未覆盖标的。每币独立月内状态。"""

    def __init__(self, home=None):
        self.home = home
        self.pages = {}
        self.series = {}
        self.last = {}
        self.held = set()
        self.listed = {}
        self.served = {}
        self.turn = 0
        self.first_ready = {}
        self.references_left = 0
        self.previous = {}
        self.ready = {}
        self.failed = {}
        self.reference_failures = {}
        self.reference_blocked = set()
        self.page_failures = {}
        self.stop = Event()
        self.thread = None
        self.target = None
        self.candidates = {}
        self.catalog = None
        self.total = 0
        self.loaded = set()
        self.warm = set()
        self.reused = set()

    def begin(self, features, prices, total, target, held, snapshot, *, observation=None):
        if self.thread and self.thread.is_alive():
            return
        specs, proof = catalog(features, target)
        eligible = {}
        self.failed = {}
        self.reference_failures = {}
        self.reference_blocked = set()
        self.page_failures = {}
        self.ready = {}
        self.total = total
        self.loaded = set()
        self.warm = set()
        self.reused = set()
        self.catalog = proof
        for name in prices:
            try:
                require(name in specs, BAD)
                if snapshot is None:
                    require(observation is not None and observation.scope == "okx-demo", BAD)
                    observation.route(name, target)
                else:
                    require(observation is None, BAD)
                    snapshot.policy.accepts(snapshot.capability, name, target)
                eligible[name] = prices[name]
            except Rejected as exc:
                self.failed[name] = str(exc)
        self.candidates = eligible
        self.held = set(held) & eligible.keys()
        # 规格中没有上市日。同名合约重新上市时，旧内存和旧页均不再适用。
        demo = _unique(features.demo_catalog["data"])
        public = _unique(features.public_catalog["data"])
        self.listed = {k: (demo[k]["listTime"], public[k]["listTime"]) for k in specs}
        self.series = {
            k: v
            for k, v in self.series.items()
            if k in specs
            and self.previous.get(k) == specs[k]
            and k in self.pages
            and self.pages[k].listed == self.listed[k]
            and v.month == month_start(target)
        }
        self.pages = {k: v for k, v in self.pages.items() if k in self.series}
        self.first_ready = {k: v for k, v in self.first_ready.items() if k in self.series}
        self.served = {k: v for k, v in self.served.items() if k in eligible}
        self.previous = specs
        self.target = target
        ordered = sorted(
            eligible,
            key=lambda s: (
                s not in held,
                -self.series[s].next_open if s in self.series and self.series[s].bars else 0,
                self.last.get(s, 0),
                -prices[s][0],
                s,
            ),
        )
        self.thread = Thread(
            target=self.collect,
            args=(features, ordered, target),
            daemon=True,
            name="autosali-confirmed-bars",
        )
        self.thread.start()

    def collect(self, features, ordered, target):
        # 只复用匿名连接和原限速器。专户、凭证、交易和保护轮询均不进入线程池。
        if not ordered or self.stop.is_set():
            return
        connection = (
            features.public_client() if hasattr(features, "public_client") else nullcontext()
        )
        with connection as client, ThreadPoolExecutor(max_workers=BATCH) as pool:
            self._collect(features, ordered, target, client, pool)

    def _collect(self, features, ordered, target, client, pool):
        end = target - MINUTE
        refs, pending, retry, attempts = {}, {}, {}, {}
        delayed = {}
        # 参考线与目标按用途分开。参考短窗无需先取满目标的月度前缀。
        targets = [(name, False) for name in ordered]
        references = [(name, True) for name in REFERENCES if ordered != [name]]
        self.references_left = len(references)
        remaining = set(ordered)
        launched = {}
        for name in ordered:
            if name not in self.series:
                series = self.series[name] = Prefix(name, target)
                self.pages[name] = Pages(
                    self.home, name, series.month, self.previous[name], self.listed[name]
                )
            if self.series[name].bars:
                self.loaded.add(name)
                self.reused.add(name)

        # 单调时钟只限制等待，绝不作为合法行情时刻。
        deadline = time.monotonic() + 900
        while remaining and not self.stop.is_set() and time.monotonic() < deadline:
            try:
                now = features.account_clock()
            except LOCAL:
                # 同一交易所时钟每次校准期间会短暂失效。等核验恢复，不能沿用旧时间。
                self.stop.wait(0.2)
                continue
            if now >= target - 10000:
                # 后台若仍有在途页，不等它返回，也不再创建本格冻结输入。
                for (name, reference), (_, reason) in delayed.items():
                    self._fail_page(name, reference, reason, target, remaining)
                for name, _ in references:
                    if name not in refs:
                        self.reference_failures.setdefault(name, "参考分钟线未在冻结前到达")
                for name in remaining & self.warm:
                    self._reference_gap(name)
                return
            deadline = min(deadline, time.monotonic() + (target - now) / 1000)
            last = min(end, now // MINUTE * MINUTE)
            for future in list(pending):
                if not future.done():
                    continue
                launched.pop(future)
                job = pending.pop(future)
                name, reference = job
                try:
                    result = future.result()
                except LOCAL as exc:
                    if getattr(exc, "kind", "") in ("rate_limit", "clock"):
                        retry[job] = time.monotonic() + 0.3
                        continue
                    failures = attempts[job] = attempts.get(job, 0) + 1
                    # 只给最后一页的明确暂缺保留整个冻结前窗口。历史缺数、错位、
                    # 非法标志和网格错误沿用原次数上限；校时不能推进时也不延长。
                    transient = isinstance(exc, _DelayedPage) and exc.end == end
                    if transient:
                        delayed.setdefault(job, (now, str(exc)))
                    else:
                        delayed.pop(job, None)
                    if failures < 4 or (transient and delayed[job][0] < now):
                        delay = min(4.0, 0.5 * 2 ** min(3, failures - 1))
                        retry[job] = time.monotonic() + delay
                    else:
                        delayed.pop(job, None)
                        reason = str(exc) if transient else "分钟线缺失、未确认或校验失败"
                        self._fail_page(name, reference, reason, target, remaining)
                    continue
                delayed.pop(job, None)
                attempts.pop(job, None)
                retry.pop(job, None)
                if reference:
                    refs[name] = result
                    self.references_left -= 1
                else:
                    self.loaded.add(name)
                    if result:
                        self.reused.add(name)
                    if self.series[name].next_open >= last:
                        self.warm.add(name)
            busy = set(pending.values())
            if last == end:
                self._freeze(features, target, remaining, busy, refs)

            if remaining and time.monotonic() >= getattr(features, "until", 0):
                # 原仓、已热和接近补齐的优先。其余按本轮公开成交额分批，慢页不占其他通道。
                jobs = [j for j in targets if j[0] in remaining]
                if last == end:
                    jobs = [
                        j
                        for j in references
                        if j[0] not in refs and j[0] not in self.reference_failures
                    ] + sorted(
                        jobs, key=lambda j: self.series[j[0]].next_open < end - PAGE * MINUTE
                    )
                # 月末只剩几十秒时，四个合约交替占用限速器会使第一个原仓也无法赶上。
                # 先给在途原仓留出下一个请求位置。慢页超过四次发起间隔即让出通道。
                priority = {
                    j
                    for j in jobs
                    if j[0] in self.held
                    and not j[1]
                    and self.series[j[0]].next_open < last
                    and (last == end or j[0] not in self.warm)
                    and retry.get(j, 0) <= time.monotonic()
                }
                urgent = priority and (
                    last == end
                    or any(
                        self.missing_pages(j[0]) * BATCH * INTERVAL * 1000 > target - 10000 - now
                        for j in priority
                    )
                )
                if urgent:
                    jobs.sort(key=lambda j: not j[1] and j not in priority)
                # 每八次目标派发预留一次给最久没得到服务的币，跨格保留轮次。
                fair = self.turn % 8 == 7
                if fair:
                    jobs.sort(
                        key=lambda j: (
                            not j[1],
                            j[0] not in self.held,
                            last == end and self.series[j[0]].next_open < end - PAGE * MINUTE
                            if not j[1]
                            else False,
                            self.served.get(j[0], 0),
                        )
                    )
                for job in jobs:
                    if len(pending) >= BATCH or self.stop.is_set():
                        break
                    if job in busy or retry.get(job, 0) > time.monotonic():
                        continue
                    name, reference = job
                    if (
                        urgent
                        and not reference
                        and job not in priority
                        and any(
                            pending[f] in priority and time.monotonic() - at < INTERVAL * BATCH
                            for f, at in launched.items()
                        )
                    ):
                        break
                    spec = self.previous[name][1]
                    if reference:
                        task = pool.submit(
                            market_rows, features, name, end, REFERENCES[name], spec, client=client
                        )
                    else:
                        series = self.series[name]
                        if series.next_open >= last or (last != end and name in self.warm):
                            continue
                        self.turn += 1
                        self.served[name] = self.turn
                        task = pool.submit(
                            _advance, features, client, series, self.pages[name], spec, last
                        )
                    pending[task] = job
                    launched[task] = time.monotonic()
                    if not reference and self.turn % 8 == 7:
                        break
            if pending:
                wait(pending, timeout=0.2, return_when=FIRST_COMPLETED)
            elif remaining:
                self.stop.wait(0.2)

    def _fail_page(self, name, reference, reason, target, remaining):
        if reference:
            self.reference_failures[name] = reason
        else:
            self.page_failures[name] = reason
            self.failed[name] = "本币" + reason
            self.last[name] = target
            remaining.discard(name)

    def _reference_gap(self, name):
        missing = sorted(set(self.reference_failures) - {name})
        if not missing:
            return False
        self.reference_blocked.add(name)
        refs = "、".join(k.split("-")[0] for k in missing)
        self.failed[name] = refs + " 参考分钟线未按时核实"
        return True

    def _freeze(self, features, target, remaining, busy, refs):
        for name in list(remaining):
            if (name, False) in busy or self.series[name].next_open != target - MINUTE:
                continue
            needed = set(REFERENCES) - {name}
            if needed - refs.keys():
                if self._reference_gap(name):
                    remaining.remove(name)
                    self.last[name] = target
                continue
            try:
                item = frozen_request(self.series[name], target, self.previous, refs)
                at = features.account_clock()
                require(at <= target - 10000, BAD)
                self.ready[name] = item
                self.first_ready.setdefault(name, at)
            except LOCAL as exc:
                if getattr(exc, "kind", "") == "clock":
                    continue
                self.failed[name] = "参考行情、精度或冻结时限不符"
            remaining.remove(name)
            self.last[name] = target

    def missing_pages(self, name):
        """按实际页边界计算未重验页数。磁盘命中、限流及重试会改变网络耗时。"""
        series = self.series.get(name)
        month = month_start(self.target)
        start = series.next_open if series else min(month, self.target - 62 * MINUTE)
        width = PAGE * MINUTE
        return (
            max(0, (self.target - MINUTE - month + width - 1) // width - (start - month) // width)
            if start < self.target - MINUTE
            else 0
        )

    def close(self):
        self.stop.set()
