"""宿主持有的公开行情适配。模拟专户和公开市场分别核验，行情预热不阻塞保护轮询。"""

import json
import re
from collections import deque
from decimal import Decimal
from threading import Event, Thread

from .okx.wire import Endpoint, check_symbol, number
from .settings import Rejected
from .updates.payload import require, sha
from .updates.research_replay import BTC, ETH, MINUTE
from .updates.streaming import Prefix, month_start
from .updates.targets import META, instrument

BAD = "目标合约规格、公开行情或时间未核实"
OHLCV = ("open", "high", "low", "close", "volume")


def market_rows(features, symbol, end, count, spec=None):
    require(0 < count <= 300, BAD)
    rows = features._get(
        Endpoint.CANDLES,
        {"instId": check_symbol(symbol), "bar": "1m", "after": str(end), "limit": str(count)},
    )
    received = features.account_clock()
    require(len(rows) == count and received >= end, BAD)
    result = []
    for i, r in enumerate(reversed(rows)):
        t = end - (count - i) * MINUTE
        require(isinstance(r, list) and len(r) == 9 and r[0] == str(t) and r[8] == "1", BAD)
        o, h, low, c = [number(x, positive=True) for x in r[1:5]]
        v = number(r[5])
        require(v > 0 or (symbol != BTC and v == 0 and o == h == low == c), BAD)
        if spec is not None:
            # OKX 永续量为张，基础币量是张数乘面值。所有价格和数量使用行情市场网格。
            require(
                spec["instId"] == symbol
                and v * Decimal(spec["ctVal"]) == number(r[6])
                and v % Decimal(spec["lotSz"]) == 0
                and all(x % Decimal(spec["tickSz"]) == 0 for x in (o, h, low, c)),
                BAD,
            )
        require(low <= min(o, c) and h >= max(o, c), BAD)
        values = dict(zip(OHLCV, (o, h, low, c, v), strict=True))
        result.append(
            {
                "open_ms": t,
                "confirmed": True,
                "received_ms": received,
                **{key: float(value) for key, value in values.items()},
            }
        )
    ready = features.account_clock()
    require(ready >= received, BAD)
    for row in result:
        row["ready_ms"] = ready
    return result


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


class Market:
    """分批处理整份清单。先续已有仓和进度，再轮转未覆盖标的。每币独立月内状态。"""

    def __init__(self):
        self.series = {}
        self.last = {}
        self.previous = {}
        self.ready = {}
        self.failed = {}
        self.stop = Event()
        self.thread = None
        self.target = None
        self.candidates = {}
        self.catalog = None
        self.total = 0
        self.loaded = set()

    def begin(self, features, prices, total, target, held, snapshot):
        if self.thread and self.thread.is_alive():
            return
        specs, proof = catalog(features, target)
        eligible = {}
        self.failed = {}
        self.ready = {}
        self.total = total
        self.loaded = set()
        self.catalog = proof
        for name in prices:
            try:
                require(name in specs, BAD)
                snapshot.policy.accepts(snapshot.capability, name, target)
                eligible[name] = prices[name]
            except Rejected as exc:
                self.failed[name] = str(exc)
        self.candidates = eligible
        self.series = {
            k: v
            for k, v in self.series.items()
            if k in specs and self.previous.get(k) == specs[k] and v.month == month_start(target)
        }
        self.previous = specs
        self.target = target
        ordered = sorted(
            eligible, key=lambda s: (s not in held, self.last.get(s, 0), -prices[s][0], s)
        )
        self.thread = Thread(
            target=self.collect,
            args=(features, ordered, target),
            daemon=True,
            name="autosali-confirmed-bars",
        )
        self.thread.start()

    def collect(self, features, ordered, target):
        # 线程只接收匿名行情对象，不持有会话、交易适配器或凭证。
        end = target - MINUTE
        refs = {}
        queue = deque(ordered)
        cold = deque()
        while (queue or cold) and not self.stop.is_set():
            if not queue:
                queue.extend(cold)
                cold.clear()
                self.stop.wait(0.25)
            try:
                now = features.account_clock()
            except (ValueError, ArithmeticError, OSError):
                self.failed[queue[0]] = "行情时钟未核实"
                return
            if now >= target - 10000:
                return
            last = min(end, now // MINUTE * MINUTE)
            if last == end:
                # 先补齐已预热的目标，避免新目标排在前面耗尽 50 秒。
                if cold:
                    queue.extendleft(reversed(cold))
                    cold.clear()
                for name, n in ((BTC, 37), (ETH, 31)):
                    if name not in refs:
                        try:
                            refs[name] = market_rows(features, name, end, n, self.previous[name][1])
                        except (ValueError, ArithmeticError, OSError):
                            pass
            name = queue.popleft()
            if name not in self.series:
                self.series[name] = Prefix(name, target)
            series = self.series[name]
            if series.next_open < last:
                count = min(300, (last - series.next_open) // MINUTE)
                try:
                    rows = market_rows(
                        features,
                        name,
                        series.next_open + count * MINUTE,
                        count,
                        self.previous[name][1],
                    )
                    series.extend(name, rows)
                    self.loaded.add(name)
                except (ValueError, ArithmeticError, OSError):
                    self.failed[name] = "目标分钟线缺失或未确认"
                    self.last[name] = target
                    continue
            if series.next_open == end:
                try:
                    item = frozen_request(series, target, self.previous, refs)
                    require(features.account_clock() <= target - 10000, BAD)
                    self.ready[name] = item
                except (ValueError, ArithmeticError, KeyError):
                    self.failed[name] = "参考行情、精度或冻结时限不符"
                self.last[name] = target
            elif series.next_open < last and last != end:
                # 月初前缀取完一个再开始下一个。最后一分钟优先补齐已预热的全部合约。
                queue.appendleft(name)
            elif last == end:
                queue.append(name)
            else:
                cold.append(name)

    def close(self):
        self.stop.set()
