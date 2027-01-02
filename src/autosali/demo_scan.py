"""仅用于确认后的模拟探索。按当时专户和公开清单取交集，分批推进。"""

from collections import defaultdict, deque
from dataclasses import dataclass, field
from decimal import Decimal
from itertools import batched

from .demo_session_orders import QUOTE_MS
from .demo_three import BAR, COST, COUNT, STEP, SYMBOLS
from .demo_three_strategy import CONTRACT
from .okx.notices import banned_at
from .okx.products import Catalog, intersection, parse_instrument
from .okx.reviews import quarantined
from .okx.wire import SYMBOL, Endpoint, Rejected, number, objects, timestamp

BATCH = 10
SLICE_MS = 2000
WINDOW_MS = STEP - 15000
PUBLIC_FILTERS = {
    "public_missing": "公开清单无合资格的同名 USDT 线性永续。",
    "public_face": "公开与模拟合约面值不同。",
    "public_history": "公开合约上市未满 31 分钟。",
}
STATUSES = {
    **PUBLIC_FILTERS,
    "queue": "等待分批回读。",
    "spec": "合约资格、规格或模拟专户交集不符。",
    "quote": "报价过期、价差过大或流动性不足。",
    "gap": "有效分钟线不足。",
    "reused": "同窗已记录，禁止重发。",
    "pending": "本轮尚未覆盖，等待后续扫描。",
    "progress": "已核对本批覆盖。",
    "unavailable": "未能核实模拟市场清单或行情，本轮不新增。",
}


def domain(symbol):
    return "original" if symbol in SYMBOLS else "unverified_extrapolation"


def _catalog(rows, at):
    result = Catalog()
    unsupported = set()
    for row in objects(rows):
        symbol = row.get("instId")
        if not isinstance(symbol, str) or not symbol:
            raise Rejected("合约标识异常")
        if not SYMBOL.fullmatch(symbol):
            if symbol.endswith("-USDT-SWAP"):
                unsupported.add(symbol)
            continue
        if symbol in result.products or symbol in result.excluded:
            raise Rejected("合约标识重复")
        try:
            product = parse_instrument(row, at)
            if product.listed_ms > at // BAR * BAR - COUNT * BAR:
                raise Rejected("上市时间不足")
        except (Rejected, ArithmeticError):
            result.exclude(symbol, "合约条件不符")
        else:
            result.products[symbol] = product
    return result, unsupported


def unambiguous(rows):
    """未知标识不猜测，重复的同名合约全部移除，清单原件仍由发布契约校验。"""
    unique = {}
    for row in rows:
        if isinstance(row, dict) and isinstance(name := row.get("instId"), str) and name:
            unique[name] = row if name not in unique else None
    return [row for row in unique.values() if row is not None]


def discover(reader, *, features=None, isolate=False, issues=None, pages=None):
    public = reader.get(Endpoint.PUBLIC, instType="SWAP") if pages is None else pages[0]
    if features is not None:
        features.demo_catalog = {
            "received_ms": features.account_clock(),
            "code": "0",
            "data": public,
        }
    private = reader.get(Endpoint.PRODUCTS, instType="SWAP") if pages is None else pages[1]
    at = reader.server_ms()
    if isolate and issues is not None:
        from collections import Counter

        for label, rows in (("公开", public), ("专户", private)):
            counts = Counter(
                row["instId"]
                for row in rows
                if isinstance(row, dict) and isinstance(row.get("instId"), str)
            )
            for name in issues:
                if not issues[name] and counts[name] != 1:
                    issues[name] = label + ("清单重复" if counts[name] else "清单缺失")
    if isolate:
        public, private = unambiguous(public), unambiguous(private)
    left, a = _catalog(public, at)
    right, b = _catalog(private, at)
    if not (left.products or left.excluded) or not (right.products or right.excluded):
        raise Rejected("无法核实公开及专户市场清单")
    blocked = set(banned_at(at) | quarantined(at))
    products = intersection(left, right, blocked).products
    if issues is not None:
        for name in issues:
            if name in products or issues[name]:
                continue
            if name in blocked:
                issues[name] = "公告隔离"
            elif name not in left.products:
                issues[name] = "公开规格不符"
            elif name not in right.products:
                issues[name] = "专户规格不符"
            else:
                issues[name] = "公开与专户规格不一致"
    universe = set(left.products) | set(right.products) | set(left.excluded) | set(right.excluded)
    return products, universe, len(a | b)


def quotes(reader, products):
    rows = reader.get(Endpoint.TICKERS, instType="SWAP")
    at = reader.server_ms()
    ranked = {}
    seen = set()
    for row in objects(rows):
        symbol = row.get("instId")
        if not isinstance(symbol, str) or symbol not in products:
            continue
        if symbol in seen:
            ranked.pop(symbol, None)
            continue
        seen.add(symbol)
        product = products[symbol]
        try:
            stamp = timestamp(row.get("ts"))
            bid, ask, bsize, asize, volume = (
                number(row.get(k), positive=True)
                for k in ("bidPx", "askPx", "bidSz", "askSz", "volCcy24h")
            )
            mid = (bid + ask) / 2
            spread = (ask - bid) * 10000 / mid
            if (
                row.get("instType") != "SWAP"
                or not 0 <= at - stamp < QUOTE_MS
                or not 0 < spread <= 10
                or bid % product.tick
                or ask % product.tick
                or bsize % product.lot
                or asize % product.lot
            ):
                continue
            # 永续 volCcy24h 为标的币数量，按当前中价估算 USDT 流动性。
            ranked[symbol] = (volume * mid, spread, stamp)
        except (Rejected, ArithmeticError):
            continue
    return ranked


def shadows(r, spread, realized=False):
    # 以单边上限 5 bp × 2 加当前全价差作统一成本情景。与实际费用、滑点分列。
    cost = Decimal(COST) + spread
    prefix = "mature" if realized else "shadow"
    return {
        "estimatedCostBps": format(cost, ".10f"),
        prefix + "LongBps": format(r - cost, ".10f"),
        prefix + "ShortBps": format(-r - cost, ".10f"),
        prefix + "FlatBps": "0",
    }


@dataclass
class Scan:
    at: int
    total: int
    unsupported: int
    queue: deque
    prices: dict
    due: dict
    recent: dict
    visited: int = 0
    predicted: int = 0
    entered: int = 0
    waiting: list = field(default_factory=list)
    gaps: dict = field(default_factory=dict)
    retried: set = field(default_factory=set)
    refused: int = 0
    cost_skips: int = 0
    rest_reason: str | None = None
    reused: int = 0
    done: int | None = None
    quoted_out: int = 0
    public_skips: dict = field(default_factory=dict)
    points: list = field(default_factory=list)
    screen: dict = field(default_factory=dict)

    def panel(self, rows=()):
        """本轮只投影允许展示的字段。原始特征、交易凭证与回执不进入筛选表。"""
        for row in rows:
            name = row["instId"]
            if name in self.screen or len(self.screen) < 256:
                self.screen[name] = point(row)
        return {
            "threeScan": self.counts(),
            "scanRows": list(self.screen.values()),
            "scanWaiting": [r["instId"] for r in self.waiting],
            "scanQueued": list(self.queue)[:256],
        }

    @classmethod
    def start(cls, at, api, journal, last):
        products, universe, unsupported, prices = api.three_market()
        recent, due = journal.three_history(at)
        # 未覆盖品种优先，其次比较当时成交额、价差和代码，避免按列表头反复抽样。
        queue = deque(
            sorted(prices, key=lambda s: (last.get(s, 0), -prices[s][0], prices[s][1], s))
        )
        scan = cls(at, len(universe) + unsupported, unsupported, queue, prices, due, recent)
        if getattr(api, "features", None):
            scan.public_skips = dict(api.features.excluded)
        eligible = products.keys() - scan.public_skips.keys()
        scan.quoted_out = len(eligible) - len(prices)
        events = []
        for code in PUBLIC_FILTERS:
            names = sorted(s for s, cause in scan.public_skips.items() if cause == code)
            events.extend(scan.groups(code, names))
        for status, symbols in (
            ("spec", universe - products.keys()),
            ("quote", eligible - prices.keys()),
            ("queue", queue),
        ):
            events.extend(scan.groups(status, sorted(symbols)))
        return scan, events

    def groups(self, status, symbols):
        for names in batched(symbols, 32):
            yield self.event(status, scanSymbols=list(names))

    def counts(self):
        return {
            "scanAt": self.at,
            "scanTotal": self.total,
            "scanUnsupported": self.unsupported,
            "scanEligible": len(self.prices),
            "scanPublicExcluded": len(self.public_skips),
            "scanVisited": self.visited,
            "scanRefused": self.refused,
            "scanReused": self.reused,
            "scanGaps": self.gaps.copy(),
            "scanQuoteExcluded": self.quoted_out,
            "scanDone": self.done,
            "scanPredicted": self.predicted,
            "scanRemaining": len(self.queue),
        }

    def event(self, status, **fields):
        return dict(
            kind="risk",
            predictionKind="three_scan",
            experimentSha256=CONTRACT,
            scanStatus=status,
            reason=STATUSES[status],
            **fields,
            **self.counts(),
        )

    def progress(self, rows):
        groups = defaultdict(list)
        for row in rows:
            if row.get("reused"):
                self.reused += 1
                groups["reused"].append(row["instId"])
            elif "probabilityUp" not in row:
                groups["gap"].append(row["instId"])
                k = row["gapReason"]
                self.gaps[k] = self.gaps.get(k, 0) + 1
            else:
                self.predicted += 1
        for status, names in groups.items():
            yield from self.groups(status, names)
        yield self.event("progress")


SAFE_REASONS = {
    "单侧费率超过五基点，未提交。",
    "标记价格偏离预测基准超过二十基点。",
    "报价或专户条件已变化，禁止新增。",
    "三分钟实验信号、费用或时效不符",
    "扫描后合约规格已变化",
}


def rank(row):
    return (
        not row.get("priority"),
        row.get("reused", False),
        row.get("side") not in ("long", "short"),
        "probabilityUp" not in row,
        -abs(Decimal(row.get("probabilityUp", ".5")) - Decimal(".5")),
        -abs(Decimal(row.get("expectedReturnBps", "0"))),
        row["instId"],
    )


def point(row):
    fields = (
        "instId",
        "assessedAt",
        "nextAt",
        "targetStart",
        "targetEnd",
        "generatedAt",
        "receivedAt",
        "probabilityUp",
        "expectedReturnBps",
        "side",
        "reused",
        "reason",
        "modelDomain",
        "featureSha256",
        "gapReason",
        "zeroMinutes",
        "lastZeroAt",
        "sizeReason",
        "plannedQty",
        "entryCheck",
        "shadowLongBps",
        "shadowShortBps",
        "shadowFlatBps",
        "estimatedCostBps",
    )
    return {k: row[k] for k in fields if k in row}
