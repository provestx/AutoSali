"""配对行情、独立标签及冷启动。专属线程不访问账户，所有交易决定仍由原会话串行消费。"""

import re
import sqlite3
import time
from copy import copy
from threading import Event, Lock, Thread

from .abi.demo_flow import INPUT
from .abi.flow_receipts import Roster
from .abi.flow_session import PairSession
from .abi.forecast_group import REVIEW
from .abi.market_input import FREEZE, ISSUE
from .abi.pair_review import Journal
from .flow_market_feed import MINUTE, PLAN, STEP, Book, Public
from .flow_market_tape import Tape, evaluate
from .flow_rates import RateWindow
from .okx.demo_clock import ticks
from .settings import Rejected
from .strategies.pair_net import screening
from .updates.payload import require


def _reason(exc):
    reason = str(exc) if isinstance(exc, Rejected) else ""
    for text, message in (
        ("clock_expired", "交易所时间样本已过期"),
        ("clock_jump", "校时期间检测到时钟跳变"),
        ("clock_consensus", "交易所时间样本不一致"),
        ("clock_rtt", "交易所校时往返过慢"),
        ("clock_window", "交易所时间与本机偏差超限"),
        ("校时失败 network", "交易所校时连接中断"),
        ("校时失败 rate_limit", "交易所校时请求受限"),
        ("校时失败 unavailable", "交易所校时服务暂不可用"),
        ("校时失败 invalid", "交易所校时响应无效"),
        ("截止", "采集时间已过，本轮已跳过"),
        ("分钟页缺行", "分钟行情缺行"),
        ("分钟线冲突", "分钟行情前后不一致"),
        ("分钟线发生修正", "分钟行情出现修正"),
        ("采集未完成", "截止前未能收齐行情"),
        ("校时", "交易所校时暂不可用"),
        ("时钟", "交易所时间偏差过大"),
        ("限频", "行情请求过于频繁"),
        ("网络", "公开行情连接中断"),
        ("预热", "分钟行情还不完整"),
        ("冻结前缺", "未能及时取得收盘数据"),
        ("资金费", "资金费数据不完整"),
        ("结算", "尚未确认结算时间"),
        ("同格实收冲突", "部分实时数据无法验证，等待下一轮"),
        ("标签", "部分预测结果尚无法核对"),
        ("库存", "正在核对持仓"),
        ("漂移", "漂移超过限制"),
        ("风险", "风险复核未通过"),
        ("估值", "等待连续估值"),
        ("迟到", "行情到达过晚，本轮已跳过"),
        ("超时", "计算超时，本轮已跳过"),
        ("名单", "合约列表尚未确认"),
        ("成交", "成交数据尚不完整"),
    ):
        if text in reason:
            return message
    return "行情尚未就绪，仍可保护和退出"


class FlowMarket:
    """构造时核对已装组件。step 只更新本机库存快照，绝不等待公共采集或模型。"""

    observer = None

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
        self._journal_ready = Event()
        self._feed = Public(self._stop)
        self._last_round = None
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
            from .flow_checkpoint import Cache

            self._book.store = Cache(self._tape.root.parent)
            self._history = None
            self._eligible = set()
            if historical is True:
                self._history = self._book.store
                self._worker = None
                self._prefix = {}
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

    def take_group(self,forecast):
        require(self.published is forecast and self.additional_bps,"本轮费用或预测不可用")
        return self._pair.take_group(forecast)

    def decide(
        self,
        *,
        journal,
        inventory,
        quotes,
        limits,
        additional_bps,
        force_exit=frozenset(),
        quote_counts=None,
    ):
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
        with screening() as counts:
            try:
                result = self._pair.decide(
                    journal=journal,
                    inventory=inventory,
                    quotes=quotes,
                    limits=limits,
                    additional_bps=additional_bps,
                    force_exit=force_exit,
                )
            finally:
                if counts:
                    self._show(
                        screenTarget=forecast.target_ms,
                        screenCounts=dict(counts) | (quote_counts or {}),
                    )
        self._show(
            decisionTarget=forecast.target_ms, decision=result.action, decisionReason=result.reason
        )
        return result

    def _roster(self, t):
        stamp, names, ready, u = self._rank
        require(t == stamp, "冻结名单错格")
        return Roster(t, self._pair.observed_input(t), names, ready, u, False)

    def _evidence_for(self, t):
        require(self._evidence and self._evidence[0] == t, "评估格次不符")
        return self._evidence[1]

    def suspend_journal(self):
        """撤下待签发的库存，不触碰已经签发的预测或观察。"""
        with self._lock:
            self._journal = None
            self._journal_ready.clear()
            self._bounded_handoff = True

    def _issue_journal(self, target):
        # 仅行情线程等待。给后续风险检查和登记预留时间，不推迟目标格。
        with self._lock:
            pending = self._journal is None
        if pending:
            now, uncertainty = self.clock()
            budget = min(ISSUE, target - now - uncertainty) - 1000
            require(
                budget > 0 and self._journal_ready.wait(budget / 1000),
                "等待库存复核，已保留观察",
            )
            now, uncertainty = self.clock()
            require(now + uncertainty < target, "本格已过签发时刻")
        with self._lock:
            require(self._journal is not None, "等待库存复核，已保留观察")
            journal, last = self._journal
            self._bounded_handoff = False
        require(
            time.monotonic() - last < 60 and not self._stop.is_set(), "等待库存复核，已保留观察"
        )
        return journal

    def _before_evaluation(self, sampled):
        # 只在常规独立仓减仓后启用。历史回执读取期间可能已经完成结算。
        with self._lock:
            if not self._bounded_handoff:
                return sampled
            require(
                self._journal is not None and not self._stop.is_set(), "等待库存复核，已保留观察"
            )
            latest, last = self._journal
        require(
            time.monotonic() - last < 60
            and (
                latest == sampled
                or (
                    latest.positions
                    and not latest.pending
                    and not latest.residual
                    and set(latest.positions) < set(sampled.positions)
                )
            ),
            "签发前库存发生变化",
        )
        return latest

    def step(self, journal):
        require(type(journal) is Journal and not self._stop.is_set(), "行情已停止或库存无效")
        with self._lock:
            self._journal = (journal, time.monotonic())
            self._journal_ready.set()
            if self._thread is None:
                self._thread = Thread(target=self._loop, name="flow-observation", daemon=True)
                self._thread.start()
            state = self._status.copy()
            if self._last_round:
                state["lastRound"] = self._last_round.copy()
        result = self.published
        state["issuedMs"] = result.target_ms if result else 0
        return state

    def _observe(self, t, *packet):
        if self.observer is not None:
            try:
                self.observer.offer(t, *packet)
            except Exception:  # noqa: BLE001
                self.observer_failed = True

    def close(self):
        self._stop.set()
        self._journal_ready.set()
        if self.observer is not None:
            try:
                self.observer.close()
            except Exception:  # noqa: BLE001
                self.observer_failed = True
        with self._lock:
            if self._thread is None:
                self._feed.close()

    def _show(self, **values):
        with self._lock:
            self._status.update(values)

    def _finish_round(self, t):
        # 仅复制本格截止时的事实。旧结果不能回填 _price、授权、当前进度或估值。
        with self._lock:
            metrics = self._status.copy()
            if metrics.get("targetMs") == t and metrics.get("recorded") != t:
                self._status.update(skippedTarget=t, skippedReason=metrics.get("reason"))
            if metrics.get("recorded") == t == metrics.get("targetMs"):
                self._status.pop("skippedTarget", None)
                self._status.pop("skippedReason", None)
                self._last_round = {
                    "targetMs": t,
                    "mature": metrics["mature"],
                    "history": metrics["history"],
                    "historyUsed": metrics["historyUsed"],
                    "valuation": metrics["valuation"],
                    "issued": metrics.get("issueTarget") == t,
                }
            return metrics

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
                    missing.append("部分实时数据无法验证，等待下一轮")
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

    def _prepare_history(self, t, book, catalog, missing):
        from .abi.flow_history import replay
        from .flow_history_feed import History

        started = time.monotonic()
        public = Public(self._stop, workers=2)
        # 独立连接与校时，按路由共用限速。预热只使用两个工作线程。
        public.locks, public.next = self._feed.locks, self._feed.next
        public.history_catalog = catalog
        book.feed = public
        try:
            history = History(book, self._history)
            self._show(
                historyTarget=t,
                historyClockError="",
                historyClockAge=None,
                historyClockRetries=0,
                historyReason="",
                cachedMinutes=0,
                historyReady=0,
                feeReady=None,
                historyPool=len(book.specs),
            )
            history.collect(
                t,
                deadline=public.sync()[0] + 6 * STEP,
                progress=lambda n: self._show(
                    historyReady=n, historyPool=len(history.assets), cachedMinutes=history.hits
                ),
                funding_progress=lambda n: self._show(feeReady=n),
            )
            collected = time.monotonic()
            total = sum(len(a.bars) for a in history.assets.values())
            self._show(
                collectMs=int(1000 * (collected - started)),
                historyMinutes=total,
                cacheHitBps=min(10000, history.hits * 10000 // max(total, 1)),
            )
            prefix = {s: history.q15(s) for s in range(t - 95 * STEP, t, STEP)}
            with self._lock:
                self._prefix = prefix
            self._show(cachedMinutes=history.hits, replayMs=0)
            for stamp in sorted(missing, reverse=True):
                if self._stop.is_set():
                    break
                try:
                    slot = history.slot(stamp)
                    row = self._history.baseline(
                        self._pair,
                        stamp,
                        slot,
                        lambda s=stamp, x=slot: replay(
                            self._pair, s, x, public.sync, cache=self._history
                        ),
                    )
                    with self._lock:
                        if stamp not in self._eligible:
                            continue
                        self._baseline[stamp] = row
                        self._status.update(
                            checkpoint=stamp,
                            history=len(self._baseline) if self._status.get("warmKnown") else 0,
                            replayMs=int(1000 * (time.monotonic() - collected)),
                        )
                except (ValueError, KeyError, IndexError, ArithmeticError) as exc:
                    self._show(historyReason=_reason(exc))
        except Exception as exc:  # noqa: BLE001
            self._show(historyReason=_reason(exc))
        finally:
            public.close()
            self._show(
                historyMs=int(1000 * (time.monotonic() - started)),
                historyRequests=public.requests,
                historyClockError=getattr(public, "clock_error", ""),
                historyClockRetries=getattr(public, "clock_retries", 0),
                historyClockAge=getattr(public, "clock_age", None),
            )

    def _schedule(self, t, missing):
        if self._worker and self._worker.is_alive():
            return
        book = copy(self._book)
        book.cache = {k: v.copy() for k, v in book.cache.items()}
        book.conflicts = book.conflicts.copy()
        book.edges = {k: v.copy() for k, v in book.edges.items()}
        self._worker = Thread(
            target=self._prepare_history,
            args=(t, book, self._feed.history_catalog, missing),
            daemon=True,
            name="history-replay",
        )
        self._worker.start()

    def _bootstrap(self, t, live, prior, *, schedule=True):
        from .updates.payload import sha

        if self._history is None or len(live) == 96:
            with self._lock:
                self._eligible = set()
                self._baseline.clear()
            self._show(history=0, warmKnown=True)
            return {}, prior
        tape, pair = self._tape, self._pair
        stamps = range(t - 104 * STEP, t - 8 * STEP, STEP)
        recorded = tape.pins(t)
        profile = pair.store._profile(t)

        def clean(s):
            return s < (self._first_live or t) and not any(
                pair.store._path(profile, s, k).exists() for k in ("forecast", "labels")
            )

        missing = {s for s in stamps if s not in recorded and clean(s)}
        with self._lock:
            self._eligible = missing
            self._baseline = {s: b for s, b in self._baseline.items() if s in missing}
            baseline = self._baseline.copy()
            prefix = self._prefix
            self._status.update(history=len(baseline), warmKnown=True)
        if schedule and (missing - baseline.keys() or prior is None):
            self._schedule(t, missing - baseline.keys())
        if schedule:
            return baseline, prior
        if prior is None and prefix:
            existing = tape.observed_since(t - 95 * STEP, t)
            values = []
            for s in range(t - 95 * STEP, t, STEP):
                if s in existing:
                    q = tape.data(s)[1]
                elif s in prefix and clean(s):
                    q = prefix[s]
                else:
                    self._show(valuationGap=s)
                    return baseline, None
                values.append([s // MINUTE, q])
            raw = pair.warm(t, values, history_pin=pair.kernel.marks.digest(values))
            prior = raw, sha(raw)
        return baseline, prior

    def _gap_report(self, gaps):
        from collections import Counter

        self._show(
            gapCount=len(gaps), gapKinds=dict(Counter(_reason(Rejected(v)) for v in gaps.values()))
        )

    def _before_record(self, read, cutoff):
        # 仅包装无写入的前置读取，绝不重放整轮、预测登记、签发或执行。
        try:
            return read()
        except Rejected as exc:
            if (
                self._status.get("recorded")
                or self._status.get("readRetryPhase")
                or not str(exc).startswith(
                    (
                        "匿名行情网络错误 ",
                        "公开行情限频 ",
                        "交易所校时失败 network",
                        "交易所校时失败 rate_limit",
                        "交易所校时失败 unavailable",
                        "交易所校时失败 clock_rtt",
                        "交易所校时异常 clock_expired",
                    )
                )
            ):
                raise
            if self._stop.is_set() or ticks() + 3000 >= self._freeze_tick:
                raise
            self._show(readRetryPhase=self._status["status"], readRetryReason=_reason(exc))
            self._feed.wait(500)
            now, u = self._feed.sync()
            require(now + u + 2000 < cutoff and not self._stop.is_set(), "重新采集已截止")
            result = read()
            self._show(readRecovered=True)
            return result

    def _slot(self, t):
        self._pending_capture = ()
        try:
            self._collect_slot(t)
        finally:
            self._observe(t, *self._pending_capture)
            self._pending_capture = ()
            # 预告仅保存一次，不能因辅助写入失败改写已完成的预测或签发。
            if self._book.edges:
                try:
                    self._tape.schedules(self._book.edges)
                except (OSError, sqlite3.Error, ValueError, TypeError):
                    self._show(scheduleWriteFailed=True)
            self._book.flush()
            self._show(cacheWriteErrors=len(self._book.write_errors))

    def _collect_slot(self, t):
        feed, book, pair, tape = self._feed, self._book, self._pair, self._tape
        self._show(
            targetMs=t,
            status="catalog",
            warmKnown=False,
            history=0,
            mature=0,
            reason="正在获取合约列表",
            pool=0,
            ready=None,
            ranked=0,
            valuation=None,
            tailReady=None,
            currentFeesReady=None,
            missedDeadline=False,
            issueTarget=0,
            historyUsed=0,
            phaseFailed="",
            readRetryPhase="",
            readRetryReason="",
            readRecovered=False,
            missingCosts=None,
            validCosts=None,
            costReads=[],
            costGaps={},
            scheduleWriteFailed=False,
            noticeIssue="",
            diagnosticWriteFailed=False,
            gapCount=0,
            gapKinds={},
            recentFallbacks=0,
            valuationChecked=False,
            valuationGap=None,
            recorded=0,
        )
        feed.until(t - STEP + 1000)
        catalog = self._before_record(lambda: feed.catalog(t), t - MINUTE - 20_000)
        book.prepare(t, catalog)
        self._show(status="labels", reason="正在核对到期的预测结果", pool=len(catalog))
        # 已有跨越当轮的相邻结算预告时，历史日历无需重复预读当前价格。
        # 没有覆盖的合约并行补预告。真实日历和结算明细仍各自核对。
        notice = None
        if not all(
            any(
                a <= t < edge[0] and edge[1] + edge[2] <= t - FREEZE
                for a, edge in book.edges.get(name, {}).items()
            )
            for name in book.names
        ):
            notice = feed.workers.submit(feed.current)
        expected = self._ingest(t)
        try:
            prior = tape.prior(t, pair)
        except (ValueError, KeyError, TypeError, ArithmeticError, sqlite3.Error):
            # 估值状态损坏不得授权，但不能中断独立观察的采集。
            prior = None
            self._show(labelReason="估值状态未核清，保留观察")
        if notice:
            try:
                book.notice(notice.result(timeout=0.25), t)
            except TimeoutError:
                notice.cancel()
                self._show(noticeIssue="预告未及时返回")
            except (ValueError, KeyError, TypeError, ArithmeticError, IndexError) as exc:
                self._show(noticeIssue=_reason(exc))
        now, u = self._before_record(feed.sync, book.end - 20_000)
        book.warm_end = min(book.end - MINUTE, ((now - u - 5000) // MINUTE) * MINUTE)
        self._show(
            status="warm",
            ready=0,
            currentFeesReady=0,
            reason="正在核对已收盘的分钟行情和结算记录",
            reusedMinutes=0,
            reusedSettlements=0,
            cacheWriteErrors=0,
        )

        def minutes(n):
            if n == len(book.names):
                self._show(status="funding", ready=n, reason="正在核对结算记录")
            else:
                self._show(ready=n)

        fees, errors, gaps = self._before_record(
            lambda: book.collect(minutes, lambda n: self._show(currentFeesReady=n)),
            book.end - 20_000,
        )
        self._show(
            recentFallbacks=len(book.recent_fallbacks),
            reusedMinutes=sum(book.hits.values()),
            reusedSettlements=len(book.fee_hits),
            cacheWriteErrors=len(book.write_errors),
        )
        if gaps:
            self._gap_report(gaps)
            first = next(iter(gaps))
            raise Rejected(f"预热缺 {len(gaps)} 币，{first} {gaps[first]}")
        try:
            self._bootstrap(t, expected, prior)
        except (ValueError, KeyError, TypeError, ArithmeticError, OSError, sqlite3.Error) as exc:
            self._show(historyReason=_reason(exc))
        self._show(valuation=prior is not None)
        # 任何一个进入排名的币缺费率，均由独立冻结检查拒绝本格。
        self._show(status="tail", reason="等待最新一分钟收盘")
        self._before_record(lambda: feed.until(book.end - 10_000), book.end - 10_000)
        try:
            historical, prior = self._bootstrap(t, expected, prior, schedule=False)
        except (ValueError, KeyError, TypeError, ArithmeticError, OSError, sqlite3.Error) as exc:
            historical, prior = {}, None
            self._show(labelReason=_reason(exc))
        self._show(valuationChecked=True, valuation=prior is not None, historyUsed=len(historical))
        cutoff = t - FREEZE - 1000
        at, uncertainty = feed.sync(force=True, deadline=cutoff, deadline_tick=self._freeze_tick)
        if at + uncertainty >= cutoff:
            self._show(missedDeadline=True)
            raise Rejected("校时完成时已过行情截止时间")
        feed.until(book.end + 1200)
        self._show(tailReady=0, status="collecting", reason="正在读取最新收盘数据")
        with RateWindow(feed, t) as rates:
            tails, gaps = feed.batch(
                book.tail,
                book.names,
                t - FREEZE - 1000,
                attempts=4,
                progress=lambda n: self._show(tailReady=n),
            )
            if gaps:
                self._gap_report(gaps)
                first = next(iter(gaps))
                raise Rejected(f"冻结前缺 {len(gaps)} 币，{first} {gaps[first]}")
            for name, error in errors.items():
                if tails[name][1] is None:
                    raise Rejected(f"{name} {error}")
            data, proof, ranks, q15 = book.packet(t, tails, fees)
            if self.observer is not None:
                self._pending_capture = book, data.copy(), proof, ranks
            self.inventory_tape = t, {k: tuple(data["rows"][k][-61:]) for k in ranks}
            self._rank = t, ranks, data["ready_ms"], data["uncertainty_ms"]
            self._show(status="frozen", reason="行情已齐，等待下一轮评估", ranked=len(ranks))
            current, extra, metrics = rates.finish(ranks)
        self._show(**metrics)
        if current:
            book.notice(current, t)
        feed.until(t - ISSUE + data["uncertainty_ms"])
        now, u = feed.clock()
        data["issued_ms"] = now
        data["uncertainty_ms"] = max(u, data["uncertainty_ms"])
        if now + u >= t:
            self._show(missedDeadline=True)
        require(now + u < t, "本格已过签发时刻")
        # 无风险窗也先收预测。未对账、超时、风险超限均不能擦掉已登记的观察。
        pin = pair.record(data, **proof)
        if self.observer is not None:
            try:
                base = self.materials.digest, pair.recorded_groups(pin), feed.clock()
            except Exception:  # noqa: BLE001
                base = None
            self._observe(t, *self._pending_capture, base)
            self._pending_capture = ()
        tape.record(t, pin, q15, catalog)
        if self._first_live is None:
            self._first_live = t
        self._show(
            recorded=t,
            status="observed",
            reason=self._status.get("labelReason") or "已有预测，等待实际行情验证",
        )
        if prior is None:
            gap = self._status.get("valuationGap")
            reason = (
                "连续估值缺少已核验的成交额，暂不开仓。" if gap else "正在核对连续行情，暂不开仓。"
            )
            self._show(reason=self._status.get("labelReason") or reason)
            return
        state, state_pin = prior
        advanced = pair.advance(t, pin, state, state_pin)
        tape.advance(t, advanced)
        if len(expected) + len(historical) < 96:
            self._show(
                reason=self._status.get("labelReason")
                or self._status.get("historyReason")
                or "正在准备风险检查所需的 96 个周期"
            )
            return
        require(extra, "本格缺少可核定的资金费上界")
        self._publish(t, data, proof, state, state_pin, expected, pin, historical, extra)

    def _publish(self, t, data, proof, state, state_pin, expected, pin, historical, extra):
        journal = self._issue_journal(t)
        self._pair.issue(
            journal,
            data,
            **proof,
            prior=state,
            prior_pin=state_pin,
            expected=expected,
            recorded_pin=pin,
            history=historical,
            check_journal=self._before_evaluation,
        )
        self._price = (t, extra, self._pair.published)
        self._show(status="issued", issueTarget=t, reason="已检查预测和风险，正在核对持仓")

    def _loop(self):
        feed = self._feed
        completed = None
        try:
            while not self._stop.is_set():
                t = None
                try:
                    before_sync = ticks()
                    now, uncertainty = feed.sync()
                    t = REVIEW.next(now)
                    if t != completed and t - now > FREEZE:
                        began = time.monotonic()
                        before = feed.requests
                        retries = getattr(feed, "clock_retries", 0)
                        waits = getattr(feed, "wait_recoveries", 0)
                        feed.clock_error = ""
                        feed.clock_age = None
                        self._freeze_tick = before_sync + (t - FREEZE - 1000 - now - uncertainty)
                        try:
                            self._slot(t)
                        finally:
                            completed = t
                            self._show(
                                slotMs=int(1000 * (time.monotonic() - began)),
                                slotRequests=feed.requests - before,
                                clockRetries=getattr(feed, "clock_retries", 0) - retries,
                                clockError=feed.clock_error,
                                clockAge=feed.clock_age,
                                waitRecoveries=getattr(feed, "wait_recoveries", 0) - waits,
                            )
                except Exception as e:  # noqa: BLE001 - 公共采集故障不得退出保护线程。
                    self._show(
                        phaseFailed=self._status.get("status", ""),
                        status="blocked",
                        reason=_reason(e),
                    )
                if self._stop.is_set():
                    break
                try:
                    if t:
                        # 在等待下一轮前写入，持续断网也不会丢失本轮失败原因。
                        if self._status.get("targetMs") == t and completed == t:
                            metrics = self._finish_round(t)
                            metrics["notRecorded"] = metrics.get("recorded") != t
                            try:
                                self._tape.diagnostic(t, metrics)
                            except (OSError, sqlite3.Error, ValueError, TypeError):
                                self._show(diagnosticWriteFailed=True)
                        feed.until(t + 1000)
                    else:
                        self._stop.wait(5)
                except Exception as e:  # noqa: BLE001
                    self._show(status="blocked", reason=_reason(e))
                    self._stop.wait(5)
        finally:
            feed.close()
