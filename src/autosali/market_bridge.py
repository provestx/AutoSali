"""匿名原件到同刻截面。单写入者按回包提交，本模块不创建连接，也不读取本机缓存。"""

from dataclasses import dataclass
from types import MappingProxyType

from .abi.market_batch import FeeRead, inspect_pool
from .abi.market_input import FREEZE, GRID, MINUTE
from .abi.public_funding import current_funding, history_funding
from .abi.public_minutes import PAGE, MinuteCache
from .market_universe import freeze_universe
from .okx.demo_clock import Anchor, ExchangeTime
from .okx.wire import ORIGIN, Endpoint
from .settings import Rejected
from .updates.payload import decode, fields, require, trusted

CATALOG = Endpoint.PUBLIC.value
CANDLES = Endpoint.CANDLES.value
HISTORY = Endpoint.FUNDING.value
CURRENT = "public/funding-rate"


@dataclass(frozen=True, slots=True, kw_only=True)
class PublicReply:
    """仅接收宿主匿名 GET 的原始字节和同次请求记录。anchor 来自已达成共识的校时器。"""

    origin: str
    route: str
    demo: bool
    query: dict
    status: int
    raw: bytes
    sha256: str
    anchor: Anchor
    received_tick_ms: int
    received_wall_ms: int
    ready_ms: int

    def __post_init__(self):
        require(type(self.query) in (dict, MappingProxyType), "匿名行情请求参数无效")
        object.__setattr__(self, "query", MappingProxyType(dict(self.query)))

    def checked(self, cutoff):
        require(
            self.origin == ORIGIN
            and self.route in (CATALOG, CANDLES, HISTORY, CURRENT)
            and type(self.demo) is bool
            and (self.route == CATALOG or not self.demo)
            and all(type(k) is type(v) is str for k, v in self.query.items()),
            "匿名行情来源、环境或请求字段不符",
        )
        require(type(self.status) is int and self.status == 200, "匿名行情 HTTP 未成功")
        require(
            type(self.raw) is bytes and 0 < len(self.raw) <= 8 * 1024**2, "匿名行情原件大小异常"
        )
        trusted(self.raw, self.sha256)
        a = self.anchor
        require(
            type(a) is Anchor
            and all(
                type(x) is int
                for x in (
                    a.server,
                    a.midpoint,
                    a.offset,
                    a.rtt,
                    self.received_tick_ms,
                    self.received_wall_ms,
                    self.ready_ms,
                )
            )
            and 0 <= a.rtt <= 2000
            and abs(a.offset) < 30000
            and (a.rtt + 1) // 2 <= self.received_tick_ms - a.midpoint < 60000,
            "匿名行情采样时钟无效",
        )
        received = a.at(self.received_tick_ms)
        require(
            abs(received - self.received_wall_ms - a.offset) <= 250
            and received <= self.ready_ms
            and self.ready_ms + a.uncertainty <= cutoff,
            "匿名行情时钟跳变或就绪迟到",
        )
        try:
            doc = decode(self.raw)
        except (ValueError, RecursionError):
            raise Rejected("匿名行情原件无法解析或有重名字段") from None
        require(
            type(doc) is dict
            and set(doc) <= {"code", "data", "msg"}
            and type(doc.get("msg", "")) is str
            and doc.get("code") == "0"
            and type(doc.get("data")) is list
            and 0 < len(doc["data"]) <= 8192,
            "匿名行情业务状态或记录数异常",
        )
        return doc["data"], {"received_ms": received, "uncertainty_ms": a.uncertainty}

    def catalog(self, *, demo, cutoff):
        rows, stamp = self.checked(cutoff)
        require(
            self.route == CATALOG and self.demo is demo and self.query == {"instType": "SWAP"},
            "合约清单请求错配",
        )
        return dict(
            stamp,
            ready_ms=self.ready_ms,
            data=rows,
            code="0",
            source="okx-demo-public" if demo else "okx-public",
        )


def _clock(clock):
    require(type(clock) is ExchangeTime, "缺少交易所校准时钟")
    snapshot = clock.snapshot()
    return snapshot.now(), snapshot.anchor.uncertainty


class MarketBridge:
    """一个目标一份双目录。跨目标可移交同规格分钟环，资金费和名单逐格重验。"""

    def __init__(self, plan, target_ms, *, demo, market, previous=None):
        require(
            GRID.accepts(target_ms) and type(demo) is type(market) is PublicReply,
            "目标或目录证据无效",
        )
        cutoff = target_ms - FREEZE
        self.pool = freeze_universe(
            plan,
            target_ms,
            demo=demo.catalog(demo=True, cutoff=cutoff),
            market=market.catalog(demo=False, cutoff=cutoff),
        )
        old = {}
        if previous is not None:
            require(
                type(previous) is MarketBridge
                and previous.pool.target_ms < target_ms
                and not previous._transferred,
                "不可复用同格、逆序或已移交的缓存",
            )
            old = previous._minutes
        self._minutes = {}
        for member in self.pool.members:
            cached = old.get(member.symbol)
            if not cached or not cached.matches_spec(member.spec):
                cached = MinuteCache(member.symbol, spec=member.spec)
            self._minutes[member.symbol] = cached
        self._funding = {n: [] for n in self.pool.names}
        self._sources = dict(plan.funding)
        self._available = max(r.ready_ms + r.anchor.uncertainty for r in (demo, market))
        self._sealed = None
        self._transferred = False
        if previous is not None:
            previous._transferred = True
            previous._minutes = {}

    def ingest(self, reply):
        """每次只提交一份已按实际请求绑定的回包。异常不允许缩小预先确定的全集。"""
        require(
            not self._transferred and self._sealed is None and type(reply) is PublicReply,
            "缓存已移交、截面已冻结或缺少回包证据",
        )
        rows, stamp = reply.checked(self.pool.cutoff_ms)
        q = dict(reply.query)
        name = q.get("instId")
        available = reply.ready_ms + reply.anchor.uncertainty
        if reply.route == CANDLES:
            fields(q, "instId", "bar", "after", "limit")
            require(
                name in self._minutes
                and q["bar"] == "1m"
                and len(rows) <= PAGE
                and q["limit"] == str(len(rows))
                and type(rows[0]) is list
                and len(rows[0]) == 9,
                "分钟线合约、周期或页长错配",
            )
            # 交易所原件为倒序。对照请求的排他上界，避免把另一页的同长原件当作命中。
            require(
                len(q["after"]) == 13
                and q["after"].isascii()
                and q["after"].isdigit()
                and self.pool.first_open_ms < int(q["after"]) <= self.pool.last_close_ms
                and rows[0][0] == str(int(q["after"]) - MINUTE)
                and type(rows[-1]) is list
                and rows[-1][:1] == [str(int(q["after"]) - len(rows) * MINUTE)],
                "分钟线原件与请求时间段不符",
            )
            added = self._minutes[name].ingest(name, rows, ready_ms=reply.ready_ms, **stamp)
            self._available = max(self._available, available)
            return added

        require(
            all(type(r) is dict and type(r.get("instId")) is str for r in rows), "资金费行缺少合约"
        )
        if reply.route == CURRENT:
            require("current" in self._sources and q == {"instId": "ANY"}, "未协商当前全池费率")
            selected = [r for r in rows if r["instId"] in self._funding]
            require(
                selected and len({r["instId"] for r in selected}) == len(selected),
                "当前费率缺失或同币重复",
            )
            parse = current_funding
        else:
            require(reply.route == HISTORY and "history" in self._sources, "未协商此行情来源")
            fields(q, "instId", "limit")
            require(
                name in self._funding
                and 1 <= len(q["limit"]) <= 3
                and q["limit"].isascii()
                and q["limit"].isdigit()
                and not q["limit"].startswith("0")
                and len(rows) <= int(q["limit"]) <= 400
                and all(r["instId"] == name for r in rows),
                "历史费率合约或页长错配",
            )
            selected = rows
            parse = history_funding
        observations = [FeeRead(parse(r, r["instId"], **stamp), reply.ready_ms) for r in selected]
        for obs in observations:
            count = 1 if reply.route == CURRENT else len(observations)
            require(len(self._funding[obs.value.symbol]) + count <= 1024, "资金费观察序列超限")
        for obs in observations:
            self._funding[obs.value.symbol].append(obs)
        self._available = max(self._available, available)
        return len(observations)

    def inspect(self):
        """离线复算和缺口诊断，不提供签发时刻证明。"""
        require(not self._transferred, "缓存已移交")
        return self._sealed or inspect_pool(self.pool, self._minutes, self._funding)

    def freeze(self, clock):
        """对完整帧生成完成时刻再验时。失败可在冻结截止前继续补缺。"""
        report = self.inspect()
        now, margin = _clock(clock)
        require(
            max(self._available, self.pool.last_close_ms) <= now - margin
            and now + margin <= self.pool.cutoff_ms,
            "全池封装未在冻结窗内完成",
        )
        if not report.gaps:
            self._sealed = report
        return report

    def for_issue(self, clock):
        require(self._sealed is not None and not self._transferred, "没有当前已冻结的完整截面")
        now, margin = _clock(clock)
        return self._sealed.for_issue(now_ms=now, uncertainty_ms=margin)
