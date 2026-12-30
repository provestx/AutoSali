"""配对行情、独立标签及冷启动。专属线程不访问账户，所有交易决定仍由原会话串行消费。"""

import re
import sqlite3
import time
from threading import Event, Lock, Thread

from .abi.demo_flow import INPUT
from .abi.flow_receipts import Roster
from .abi.flow_session import PairSession
from .abi.forecast_group import REVIEW
from .abi.market_input import FREEZE, ISSUE
from .abi.pair_review import Journal
from .flow_market_feed import MINUTE, PLAN, STEP, Book, Public, costs
from .flow_market_tape import Tape, evaluate
from .settings import Rejected
from .updates.payload import require


def _reason(exc):
    reason = str(exc) if isinstance(exc, Rejected) else ""
    for text, message in (
        ("校时", "交易所校时暂不可用"),
        ("时钟", "交易所时钟未达要求"),
        ("限频", "公开行情限频"),
        ("预热", "分钟线预热仍有缺口"),
        ("冻结前缺", "收盘确认未在冻结前收齐"),
        ("资金费", "资金费实收不完整"),
        ("结算", "独立结算日历未核清"),
        ("同格实收冲突", "实收原件无对应锚，等待该格滑出"),
        ("标签", "四期实际标签暂缺"),
        ("库存", "等待库存复核"),
        ("漂移", "漂移超过限制"),
        ("风险", "风险复核未通过"),
        ("估值", "等待连续估值"),
        ("迟到", "实收超过本格时限"),
        ("超时", "计算超过本格时限"),
        ("名单", "全池名单未核清"),
        ("成交", "确认成交线未齐"),
        ("网络", "公开行情连接中断"),
    ):
        if text in reason:
            return message
    return "公开观察未完成，保留保护和退出"


class FlowMarket:
    """构造时核对已装组件。step 只更新本机库存快照，绝不等待公共采集或模型。"""

    def __init__(self, *, version, manifest, root, historical=False):
        require(
            type(manifest) is str
            and re.fullmatch("[0-9a-f]{64}", manifest)
            and PLAN.digest == INPUT["planSha256"],
            "行情计划或版本摘要无效",
        )
        self._stop = Event()
        self._lock = Lock()
        self._thread = None
        self._journal = None
        self._feed = Public(self._stop)
        self._status = {
            "targetMs": 0,
            "issuedMs": 0,
            "status": "idle",
            "reason": "等待公开行情",
            "pool": 0,
            "ready": 0,
            "ranked": 0,
            "mature": 0,
            "required": 96,
            "recorded": 0,
        }
        self._price = (0, {}, None)
        self._rank = None
        self._evidence = None
        try:
            self._tape = Tape(root, manifest)
            self._pair = PairSession(
                version=version,
                historical=historical,
                manifest=manifest,
                clock=self._feed.clock,
                archive=self._tape.archive,
                roster=self._roster,
                labels=lambda t: self._evidence_for(t)[0],
                exclusions=lambda t: self._evidence_for(t)[1],
            )
            self.materials = self._pair.materials
            self._book = Book(self._feed)
            self._first_live = None
            self._baseline = {}
            self._history = None
            if historical is True:
                from .flow_history_feed import History

                self._history = History(self._book)
            self._book.edges = {
                s: {int(k): v for k, v in table.items()}
                for s, table in self._tape.schedules().items()
            }
        except BaseException:
            self._feed.close()
            raise

    def clock(self):
        return self._feed.clock()

    @property
    def published(self):
        if self._stop.is_set():
            return None
        forecast = self._price[2]
        if forecast and self._price[0] == forecast.target_ms:
            try:
                now, u = self._feed.clock()
            except Rejected:
                return None
            if now + u < forecast.target_ms + STEP:
                return forecast
        return None

    @property
    def additional_bps(self):
        t, prices, _ = self._price
        result = self.published
        if result and result.target_ms == t:
            return prices.copy()
        return {}

    @property
    def funding_window_ms(self):
        t = self._price[0]
        return (t, t + STEP) if t else None

    def decide(self, *, journal, inventory, quotes, limits, additional_bps, force_exit=frozenset()):
        forecast = self.published
        require(
            forecast
            and self._pair.published is forecast
            and forecast.target_ms == self._price[0]
            and type(additional_bps) is dict
            and additional_bps
            and all(
                k in self._price[1] and v >= self._price[1][k] for k, v in additional_bps.items()
            ),
            "本格预测或可见资金费无效",
        )
        return self._pair.decide(
            journal=journal,
            inventory=inventory,
            quotes=quotes,
            limits=limits,
            additional_bps=additional_bps,
            force_exit=force_exit,
        )

    def _roster(self, t):
        stamp, names, ready, u = self._rank
        require(t == stamp, "冻结名单错格")
        return Roster(t, self._pair.observed_input(t), names, ready, u, False)

    def _evidence_for(self, t):
        require(self._evidence and self._evidence[0] == t, "评估格次不符")
        return self._evidence[1]

    def step(self, journal):
        require(type(journal) is Journal and not self._stop.is_set(), "行情已停止或库存无效")
        with self._lock:
            self._journal = (journal, time.monotonic())
            if self._thread is None:
                self._thread = Thread(target=self._loop, name="flow-observation", daemon=True)
                self._thread.start()
            state = self._status.copy()
        result = self.published
        state["issuedMs"] = result.target_ms if result else 0
        return state

    def close(self):
        self._stop.set()
        with self._lock:
            if self._thread is None:
                self._feed.close()

    def _show(self, **values):
        with self._lock:
            self._status.update(values)

    def _ingest(self, t):
        tape = self._tape
        pins = tape.pins(t)
        missing = []
        for stamp, pin in reversed(pins.items()):
            if pin is not None:
                continue
            if self._feed.sync()[0] >= t - 240_000:
                break
            try:
                store = self._pair.store
                if store._path(store._profile(stamp), stamp, "labels").exists():
                    missing.append("实收原件无对应锚，等待该格滑出")
                    continue
                forecast, _, specs = tape.data(stamp)
                self._evidence = stamp, evaluate(self._feed, stamp, specs, t - 220_000)
                # 先保存独立锚，再让本格参与当前及后续窗口。崩溃孤件不可自证。
                pin = self._pair.ingest(stamp, expected_forecast=forecast)
                tape.save_labels(stamp, pin)
                pins[stamp] = pin
            except (ValueError, KeyError, TypeError, ArithmeticError, OSError, sqlite3.Error) as e:
                missing.append(_reason(e))
            finally:
                self._evidence = None
        complete = {k: v for k, v in pins.items() if v is not None}
        self._show(mature=len(complete), history=0, labelReason=missing[0] if missing else "")
        return complete

    def _bootstrap(self, t, live, prior):
        """只补本场开始前的基准。实收已出现但未核清或有孤件的格绝不改走历史。"""
        feed, tape, pair = self._feed, self._tape, self._pair
        if self._history is None or len(live) == 96:
            self._baseline.clear()
            return {}, prior
        from .abi.flow_history import replay
        from .updates.payload import sha

        stamps = range(t - 104 * STEP, t - 8 * STEP, STEP)
        recorded = tape.pins(t)
        missing = {s for s in stamps if s not in recorded and s < (self._first_live or t)}
        self._baseline = {s: b for s, b in self._baseline.items() if s in missing}
        self._show(history=len(self._baseline))
        if not missing:
            return {}, prior
        profile = pair.store._profile(t)
        try:
            if self._baseline.keys() != missing or prior is None:
                self._show(status="replay", reason="准备公开历史与独立结算日历", ready=0)
                self._history.collect(
                    t, deadline=t - 105_000, progress=lambda n: self._show(ready=n)
                )
            if prior is None:
                # 历史只能用于启动成交额。已有的真实成交额和估值状态优先。
                existing = tape.observed_since(t - 95 * STEP, t)
                prefix = []
                for s in range(t - 95 * STEP, t, STEP):
                    if s in existing:
                        q15 = tape.data(s)[1]
                    else:
                        require(s < (self._first_live or t), "中途缺格，保留真实估值边界")
                        q15 = self._history.q15(s)
                    prefix.append([s // MINUTE, q15])
                raw = pair.warm(t, prefix, history_pin=pair.kernel.marks.digest(prefix))
                prior = raw, sha(raw)
            self._show(status="replay", reason="按当时截止线逐格复算历史")
            gaps = 0
            for s in sorted(missing - self._baseline.keys(), reverse=True):
                if self._stop.is_set() or feed.sync()[0] >= t - 95_000:
                    break
                try:
                    require(
                        not any(
                            pair.store._path(profile, s, k).exists() for k in ("forecast", "labels")
                        ),
                        "实收孤件禁止历史覆盖",
                    )
                    slot = self._history.slot(s)
                    self._baseline[s] = replay(pair, s, slot, feed.sync)
                    self._show(history=len(self._baseline))
                except (ValueError, KeyError, TypeError, ArithmeticError, IndexError) as e:
                    gaps += 1
                    if gaps == 1:
                        self._show(labelReason="历史复算未齐，" + _reason(e))
            if gaps == 0 and len(self._baseline) + len(live) < 96:
                self._show(labelReason="历史复算尚未齐备，下一格继续")
        except (ValueError, KeyError, TypeError, ArithmeticError, OSError, sqlite3.Error) as e:
            self._show(labelReason="历史预热未完成，" + _reason(e))
        return self._baseline.copy(), prior

    def _slot(self, t):
        feed, book, pair, tape = self._feed, self._book, self._pair, self._tape
        self._show(
            targetMs=t, status="catalog", reason="核对本格独立公开母集", pool=0, ready=0, ranked=0
        )
        feed.until(t - STEP + 1000)
        catalog = feed.catalog(t)
        book.prepare(t, catalog)
        self._show(status="labels", reason="独立核对到期四期标签", pool=len(catalog))
        book.notice(feed.current(), t)
        tape.schedules(book.edges)
        expected = self._ingest(t)
        try:
            prior = tape.prior(t, pair)
        except (ValueError, KeyError, TypeError, ArithmeticError, sqlite3.Error):
            # 估值状态损坏不得授权，但不能中断独立观察的采集。
            prior = None
            self._show(labelReason="估值状态未核清，保留观察")
        now, u = feed.sync()
        book.warm_end = min(book.end - MINUTE, ((now - u - 5000) // MINUTE) * MINUTE)
        self._show(status="warm", reason="预热已确认分钟线，核对历史重叠")
        _, gaps = feed.batch(
            book.warm, book.names, book.end - 20_000, progress=lambda n: self._show(ready=n)
        )
        if gaps:
            first = next(iter(gaps))
            raise Rejected(f"预热缺 {len(gaps)} 币，{first} {gaps[first]}")
        self._show(status="funding", reason="核对独立结算日历与实际结算")
        fees, errors = feed.batch(book.funding, book.names, book.end - 10_000, attempts=2)
        historical, prior = self._bootstrap(t, expected, prior)
        # 任何一个进入排名的币缺费率，均由独立冻结检查拒绝本格。
        self._show(status="tail", reason="等待末根确认，收盘后补尾")
        feed.until(book.end - 10_000)
        feed.sync(force=True)
        feed.until(book.end + 1200)
        tails, gaps = feed.batch(
            book.tail,
            book.names,
            t - FREEZE - 1000,
            attempts=4,
            progress=lambda n: self._show(ready=n),
        )
        if gaps:
            first = next(iter(gaps))
            raise Rejected(f"冻结前缺 {len(gaps)} 币，{first} {gaps[first]}")
        for name, error in errors.items():
            if tails[name][1] is None:
                raise Rejected(f"{name} {error}")
        data, proof, ranks, q15 = book.packet(t, tails, fees)
        self._rank = t, ranks, data["ready_ms"], data["uncertainty_ms"]
        self._show(status="frozen", reason="完整截面已冻结，等待目标格", ranked=len(ranks))
        # 当前费率不混入历史模型特征。缺少上界的币在策略端没有额外成本授权。
        try:
            current = feed.current()
            extra = costs(current, ranks, t)
            book.notice(current, t)
            tape.schedules(book.edges)
        except (ValueError, KeyError, TypeError, ArithmeticError):
            extra = {}
        feed.until(t - ISSUE + data["uncertainty_ms"])
        now, u = feed.clock()
        data["issued_ms"] = now
        data["uncertainty_ms"] = max(u, data["uncertainty_ms"])
        require(now + u < t, "本格已过签发时刻")
        # 无风险窗也先收预测。未对账、超时、风险超限均不能擦掉已登记的观察。
        pin = pair.record(data, **proof)
        tape.record(t, pin, q15, catalog)
        if self._first_live is None:
            self._first_live = t
        self._show(
            recorded=t,
            status="observed",
            reason=self._status.get("labelReason") or "已收预测，继续积累实际标签",
        )
        if prior is None:
            return
        state, state_pin = prior
        advanced = pair.advance(t, pin, state, state_pin)
        tape.advance(t, advanced)
        if len(expected) + len(historical) < 96:
            return
        require(extra, "本格缺少可核定的资金费上界")
        with self._lock:
            journal, last = self._journal
        require(
            time.monotonic() - last < 60 and not self._stop.is_set(), "等待库存复核，已保留观察"
        )
        pair.issue(
            journal,
            data,
            **proof,
            prior=state,
            prior_pin=state_pin,
            expected=expected,
            recorded_pin=pin,
            history=historical,
        )
        self._price = (t, extra, pair.published)
        self._show(status="issued", reason="当格预测与风险已核对，等待库存复核")

    def _loop(self):
        feed = self._feed
        try:
            while not self._stop.is_set():
                t = None
                try:
                    now, _ = feed.sync()
                    t = REVIEW.next(now)
                    if t - now > FREEZE:
                        self._slot(t)
                except Exception as e:  # noqa: BLE001 - 公共采集故障不得退出保护线程。
                    self._show(status="blocked", reason=_reason(e))
                if self._stop.is_set():
                    break
                try:
                    if t:
                        feed.until(t + 1000)
                    else:
                        self._stop.wait(5)
                except Exception as e:  # noqa: BLE001
                    self._show(status="blocked", reason=_reason(e))
                    self._stop.wait(5)
        finally:
            feed.close()
