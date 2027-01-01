"""公开档案预热，绝不是历史现场收件或下单授权。

按当次可见产品及可证上市、公告、隔离时刻构造逐格代理。已消失合约、历史合约
规格和历史停牌不可完整还原。资金费采用结算时间至少滞后一小时的事后结算值，
发布时间未知。全部实际收包时钟均保留，不填过去的签发时间或现场实收表。
"""

from dataclasses import dataclass
from decimal import Decimal, localcontext
from math import fsum, isfinite

import msgspec

from .abi.cross_section import _EXACT, exclusion
from .abi.demo_flow import INPUT, operators
from .abi.forecast_group import HORIZONS, REVIEW
from .abi.market_input import FREEZE, MINUTE
from .abi.public_minutes import PAGE
from .abi.replay_window import Window
from .flow_market_feed import HOUR, LENGTH, PLAN, STEP, calendar
from .market_universe import SPEC, _spec
from .okx.notices import banned_at
from .okx.reviews import quarantined
from .settings import Rejected
from .strategies.contract import encode
from .updates.payload import require, sha

_ZERO = (0.0,) * 7


@dataclass(frozen=True, slots=True)
class Historical:
    window: Window
    q15: dict
    labels: dict
    excluded: dict
    received_ms: int
    uncertainty_ms: int
    labels_received_ms: int
    historical_proxy: bool = True
    trading_authority: bool = False
    numeric_pin: str | None = None

    @property
    def received_upper_ms(self):
        return max(self.received_ms + self.uncertainty_ms, self.labels_received_ms)

    def compute(self, kernel, materials):
        """仅调用已安装且验过摘要的数值原语。现场 kernel.compute 的签发约束不变。"""
        operators(kernel)
        w = self.window
        t = w.target_ms
        require(
            t >= materials.first_replay_ms
            and kernel.INPUT == INPUT
            and len(w.rank_ids) >= 4
            and kernel.p.BTC in w.rank_ids,
            "历史目标早于模型可复算时间或缺少参照币",
        )
        charge = {k: [] for k in w.rank_ids}
        for when, symbol, bps, received, ready, u in w.events:
            require(
                symbol in charge
                and t - 25 * HOUR < when <= t - HOUR
                and when <= received <= ready
                and received + u <= self.received_upper_ms,
                "历史结算对应时刻无效",
            )
            charge[symbol].append((when // MINUTE, float(bps)))
        p = kernel.p
        bodies = dict(zip(w.ordered_ids, w.values, strict=True))
        rows = []
        for name in w.rank_ids:
            series = bodies[name]
            start = next(i for i, x in enumerate(series) if x[-1])
            rows.append(p.market(series, start, t // MINUTE, charge[name]))
        p.cross(
            rows,
            w.rank_ids.index(p.BTC),
            t // MINUTE,
            {"start": materials.first_replay_ms // MINUTE},
        )
        results = [
            p.joint(materials.members, row, k, t // MINUTE)
            for k, row in zip(w.rank_ids, rows, strict=True)
        ]
        refs = sorted(range(len(rows)), key=lambda i: -results[i]["adv"])[:2]
        center = p.mean([rows[i]["ridge"] for i in refs])
        for k, row, result in zip(w.rank_ids, rows, results, strict=True):
            p.advisory(row, result, center, materials.members)
            require(
                result["minute"] == t // MINUTE
                and result["inst_id"] == k
                and all(isfinite(v) for v in result.values() if type(v) is float),
                "历史估值输出不完整或非有限",
            )
        return results


def _identities(book, t):
    when, proof, entries = book.feed.history_catalog
    require(when == t and book.end == t - MINUTE, "历史代理与当前目录不同格")
    specs = book.specs.copy()
    # 当前仍可见但后续才被隔离的品种，不能直接从此前排名中消失。
    earliest = t - 104 * STEP
    newly = (banned_at(t - FREEZE) | quarantined(t - FREEZE)) - (
        banned_at(earliest - FREEZE) | quarantined(earliest - FREEZE)
    )
    for name in newly:
        if name.endswith("-USDT-SWAP") and not name.startswith(("TEST", "BNB-")):
            require(name in entries, "旧合约已从当前公开目录移除，无法重建")
            specs[name] = dict(zip(SPEC, _spec(entries[name], t), strict=True))
    sets = {}
    for i in range(104, 0, -1):
        stamp = t - i * STEP
        blocked = banned_at(stamp - FREEZE) | quarantined(stamp - FREEZE)
        sets[stamp] = tuple(
            k
            for k, spec in sorted(specs.items())
            if k not in blocked and int(spec["listTime"]) <= stamp - (PLAN.minutes + 1) * MINUTE
        )
    return {k: specs[k] for k in sorted(set().union(*sets.values()))}, sets, proof


def _values(b):
    return tuple(map(float, (b.open, b.high, b.low, b.close, b.contracts, b.quote_volume))) + (1.0,)


class _Asset:
    def __init__(self, spec):
        self.spec = spec
        self.listed = int(spec["listTime"])
        self.bars = {}
        self.blocks = {}
        self.conflict = 0
        self.prior = ()
        self.fees = {}
        self.until = 0
        self.rechecked = {}

    def update(self, history, k):
        start = history.first
        feed = history.book.feed
        self.bars = {ts: v for ts, v in self.bars.items() if ts >= start}
        self.blocks = {ts: v for ts, v in self.blocks.items() if ts >= start}
        self.rechecked = {ts: v for ts, v in self.rechecked.items() if ts >= history.stamps[0]}
        require(max(self.conflict, history.book.conflicts.get(k, 0)) < start, "分钟线出现更正")
        left = max(start, ((self.listed + MINUTE - 1) // MINUTE) * MINUTE)
        end = history.target - STEP
        for ts, bar in history.book.cache.get(k, {}).items():
            if left <= ts < end:
                old = self.bars.setdefault(ts, bar)
                if old is not bar and not old._same_trade(bar):
                    self.conflict = ts
                    raise Rejected("公开历史与当期重叠分钟线冲突")
        # 避免同页内跨越长缓存区段。先取近页，以便跨格复用未完成的进度。
        right = end
        while right > left:
            if right - MINUTE in self.bars:
                right -= MINUTE
                continue
            count = 1
            while (
                count < PAGE
                and right - (count + 1) * MINUTE >= left
                and right - (count + 1) * MINUTE not in self.bars
            ):
                count += 1
            history.check_time()
            rows = feed.bars(self.spec, right, count)
            for bar in rows:
                self.bars[bar.open_ms] = bar
            right -= count * MINUTE
        self._index(history, k)
        return True

    def _index(self, history, k):
        # 以 15 分钟为块预先绑定原值、实收和上市前缀，重叠窗口不重复编码整池。
        self.summary = {}
        self.rows = []
        active = [0]
        quote = [Decimal(0)]
        zero = None
        with localcontext(_EXACT):
            for left in range(history.first, history.target - STEP - MINUTE, STEP):
                block = self.blocks.get(left)
                if block is None:
                    raw = []
                    observed = [(0, 0)]
                    values = []
                    for at in range(left, left + STEP, MINUTE):
                        if at < self.listed:
                            raw.append(None)
                            values.append(_ZERO)
                        else:
                            b = self.bars[at]
                            require(
                                b.symbol == k and b.open_ms == at and b.confirmed, "原始分钟线错位"
                            )
                            raw.append(
                                (
                                    str(b.open),
                                    str(b.high),
                                    str(b.low),
                                    str(b.close),
                                    str(b.contracts),
                                    str(b.base_volume),
                                    str(b.quote_volume),
                                    b.received_ms,
                                    b.ready_ms,
                                    b.uncertainty_ms,
                                )
                            )
                            values.append(_values(b))
                            observed.append((b.received_ms, b.uncertainty_ms))
                    block = self.blocks[left] = (
                        tuple(values),
                        sha(msgspec.json.encode([left, raw])),
                        max(observed, key=sum),
                    )
                self.rows.extend(block[0])
                for ts in range(left, left + STEP, MINUTE):
                    b = self.bars.get(ts)
                    if not b or not b.contracts:
                        zero = ts
                    active.append(active[-1] + int(bool(b and b.contracts)))
                    quote.append(quote[-1] + (b.quote_volume if b else Decimal(0)))
                stamp = left + STEP + MINUTE
                if stamp not in history.members or k not in history.members[stamp]:
                    continue
                why = exclusion(
                    PLAN,
                    active[-1] - active[-PLAN.minutes - 1],
                    zero is None or zero < stamp - (PLAN.active_suffix + 1) * MINUTE,
                    quote[-1] - quote[-PLAN.minutes - 1],
                )
                self.summary[stamp] = (why, fsum(v[5] for v in block[0]))
        self.rows = tuple(self.rows)

    def supplement(self, history, k):
        # 仅对进入过历史排名的币查询；两次响应的职责严格分离。
        feed = history.book.feed
        stamps = [s for s in history.stamps if s in self.summary and not self.summary[s][0]]
        if not stamps:
            return
        end = stamps[-1] - HOUR
        if self.until < end:
            history.check_time()
            prior, anchor = feed.schedule(k, history.stamps[0] - 25 * HOUR, end)
            history.check_time()
            fees = feed.history(k, end + 1, 64)
            ready = feed.clock()[0]
            for fee in fees:
                old = self.fees.get(fee.funding_ms)
                require(not old or old[0].realized_rate == fee.realized_rate, "历史结算值发生更正")
                self.fees.setdefault(fee.funding_ms, (fee, ready))
            self.fees = {ts: x for ts, x in self.fees.items() if ts > history.stamps[0] - 25 * HOUR}
            self.prior = prior
            self.anchor = anchor
            self.until = (end // HOUR + 1) * HOUR - 1
        for s in stamps:
            bad = self.missing(s)
            if bad and s not in self.rechecked:
                try:
                    history.check_time()
                except Rejected:
                    # 只在整批结算已核对后保存进度。未完成的复查不写入，也不视为已就绪。
                    if history.cache:
                        require(history.cache.checkpoint(self), "结算检查点未落盘")
                    raise
                try:
                    # 最新接口仅覆盖近 1440 根。更早的格用独立边界再取一页，不能将空响应当证明。
                    recent = feed.clock()[0] - s < 1435 * MINUTE
                    other = feed.bars(self.spec, s + 120 * MINUTE, 121, recent=recent)
                    require(
                        all(self.bars[b.open_ms]._same_trade(b) for b in other),
                        "缺标核查收到不同原件",
                    )
                    self.rechecked[s] = (other[0].received_ms, other[0].uncertainty_ms)
                except Rejected:
                    # 无独立证据时仅阻断该格，下一轮继续尝试。
                    continue

    def missing(self, s):
        return [
            str(h // 60)
            for h in HORIZONS
            if not self.bars[s - MINUTE].contracts or not self.bars[s + h * 1000 - MINUTE].contracts
        ]

    def events(self, history, k, stamp):
        require(self.until >= stamp - HOUR, "未取得独立结算证据")
        expected = calendar(stamp, self.listed, self.prior, history.book.edges.get(k, {}))
        seen = tuple(sorted(ts for ts in self.fees if stamp - 25 * HOUR < ts <= stamp - HOUR))
        require(seen == expected, "历史结算不完整或与独立日历不符")
        out = []
        for ts in expected:
            f, ready = self.fees[ts]
            require(
                f.funding_ms <= f.received_ms - f.uncertainty_ms and f.received_ms <= ready,
                "历史结算收件时刻异常",
            )
            out.append(
                (ts, k, str(f.realized_rate * 10000), f.received_ms, ready, f.uncertainty_ms)
            )
        return out

    def labels(self, stamp):
        missing = self.missing(stamp)
        require(not missing or stamp in self.rechecked, "缺标未完成独立核对")
        base = self.bars[stamp - MINUTE].close
        with localcontext() as ctx:
            ctx.prec = 40
            out = {
                str(h // 60): (
                    None
                    if str(h // 60) in missing
                    else (self.bars[stamp + h * 1000 - MINUTE].close / base - 1) * 10000
                )
                for h in HORIZONS
            }
        upper = max(
            self.bars[k].received_ms + self.bars[k].uncertainty_ms
            for k in range(stamp - MINUTE, stamp + 120 * MINUTE, MINUTE)
        )
        if missing:
            upper = max(upper, sum(self.rechecked[stamp]))
        return out, missing, upper


class History:
    """单写者调用。每格沿用已核公共分钟对象，进度不足时不提交半份历史窗口。"""

    def __init__(self, book, cache=None):
        self.cache = cache
        self.loaded = {}
        self.book = book
        self.assets = {}
        self.complete = False

    @property
    def hits(self):
        return sum(self.loaded.values())

    def check_time(self):
        now, u = self.book.feed.sync()
        require(
            not self.book.feed.stop.is_set() and now + u + 1800 < self.deadline, "历史预热稍后继续"
        )

    def collect(self, target_ms, *, deadline, progress=None, funding_progress=None):
        self.complete = False
        t = target_ms
        require(
            REVIEW.accepts(t)
            and type(deadline) is int
            and deadline > 0
            and PLAN.digest == INPUT["planSha256"],
            "历史计划或预热截止无效",
        )
        self.deadline = deadline
        self.check_time()
        now, u = self.book.feed.clock()
        require(now - u >= t - STEP, "最近目标标签尚未成熟")
        self.target = t
        specs, self.members, self.catalog = _identities(self.book, t)
        self.stamps = tuple(range(t - 104 * STEP, t - 8 * STEP, STEP))
        self.first = self.stamps[0] - (LENGTH + 1) * MINUTE
        self.assets = {
            k: (
                self.assets[k] if k in self.assets and self.assets[k].spec == spec else _Asset(spec)
            )
            for k, spec in specs.items()
        }

        def ingest(k):
            asset = self.assets[k]
            if self.cache and not asset.bars:
                self.cache.restore(asset)
                self.loaded[k] = sum(self.first <= ts < self.target - STEP for ts in asset.bars)
            try:
                return asset.update(self, k)
            finally:
                if self.cache:
                    require(self.cache.checkpoint(asset), "历史分钟检查点未落盘")

        def fees(k):
            result = self.assets[k].supplement(self, k)
            if self.cache:
                require(self.cache.checkpoint(self.assets[k]), "结算检查点未落盘")
            return result

        _, errors = self.book.feed.batch(
            ingest, self.assets, deadline - 1500, progress=progress, attempts=2
        )
        if errors:
            raise Rejected("历史分钟未齐 " + str(len(errors)) + " " + next(iter(errors.values())))
        self.check_time()
        _, errors = self.book.feed.batch(
            fees, self.assets, deadline - 1500, attempts=2, progress=funding_progress
        )
        if errors:
            raise Rejected("历史资金费未齐 " + str(len(errors)) + " " + next(iter(errors.values())))
        self.check_time()
        self.complete = True
        return self

    def q15(self, stamp):
        require(self.complete and stamp in self.members, "不在公开历史窗口内")
        out = {
            k: self.assets[k].summary[stamp][1]
            for k in self.members[stamp]
            if not self.assets[k].summary[stamp][0]
        }
        require(len(out) >= 4 and "BTC-USDT-SWAP" in out, "历史排名缺少基准或不足四币")
        return out

    def slot(self, stamp):
        require(self.complete and stamp in self.stamps, "无已成熟的完整历史格")
        q15 = self.q15(stamp)
        names = self.members[stamp]
        ranked = tuple(q15)
        start = stamp - (LENGTH + 1) * MINUTE
        opens = tuple(range(start, stamp - MINUTE, MINUTE))
        offset = (start - self.first) // MINUTE
        exclusions = []
        values = []
        events = []
        labels = {}
        excluded = {}
        inputs = []
        numeric = []
        labels_upper = 0
        clocks = [(self.catalog[1], self.catalog[3])]
        for k in names:
            asset = self.assets[k]
            why, _ = asset.summary[stamp]
            series = asset.rows[offset : offset + LENGTH]
            require(len(series) == LENGTH, "历史窗口截断")
            values.append(series)
            # 只取覆盖输入区间的块，不将成熟标签或之后才可见的 OHLC 混入特征摘要。
            blocks = [asset.blocks[x] for x in range(start, stamp - MINUTE, STEP)]
            clocks.append(max((row[2] for row in blocks), key=sum))
            inputs.append((k, asset.spec, [row[1] for row in blocks]))
            if why:
                exclusions.append((k, why))
                continue
            # 按实际参与运算的规格、已确认分钟块和结算值绑定。重新读取目录的
            # 时间仍进入完整证据摘要，不参与纯数值重复计算的判断。
            numeric.append(inputs[-1])
            rows = asset.events(self, k, stamp)
            events.extend(rows)
            clocks.extend((e[3], e[5]) for e in rows)
            if asset.anchor:
                clocks.append(asset.anchor)
            evidence = [
                (when, *v)
                for when, v in sorted(self.book.edges.get(k, {}).items())
                if v[1] + v[2] <= stamp - FREEZE and when <= stamp - HOUR
            ]
            inputs.append(
                (
                    "calendar",
                    k,
                    [x for x in asset.prior if x <= stamp - HOUR],
                    asset.anchor,
                    evidence,
                )
            )
            labels[k], missing, upper = asset.labels(stamp)
            labels_upper = max(labels_upper, upper)
            if missing:
                excluded[k] = {"reason": "missing-label", "periods": missing}
        require(len(excluded) < len(ranked), "整格无可评的历史标签")
        events.sort()
        pin = sha(
            encode(
                [
                    "historical-proxy.v1",
                    PLAN.digest,
                    stamp,
                    opens,
                    self.catalog,
                    names,
                    ranked,
                    exclusions,
                    inputs,
                    events,
                ]
            )
        )
        window = Window(
            stamp, names, ranked, tuple(exclusions), opens, tuple(values), tuple(events), pin
        )
        received, uncertainty = max(clocks, key=sum)
        numeric_pin = sha(
            msgspec.msgpack.encode([PLAN.digest, stamp, ranked, numeric, [e[:3] for e in events]])
        )
        return Historical(
            window,
            q15,
            labels,
            excluded,
            received,
            uncertainty,
            labels_upper,
            numeric_pin=numeric_pin,
        )
