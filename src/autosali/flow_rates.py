"""当轮公开费率。只保留至本格结束，不进入行情缓存和预测输入。"""

from collections import Counter
from concurrent.futures import TimeoutError
from threading import Event, Lock

from .abi.market_input import ISSUE
from .flow_market_feed import ClockFault, costs
from .settings import Rejected


def _reason(exc):
    if isinstance(exc, ClockFault) or "校时" in str(exc):
        return "校时异常"
    for word in ("网络", "限频", "截止", "响应为空"):
        if word in str(exc):
            return word
    return "响应无效"


class RateWindow:
    """补尾时预约首读，临近签发再查。主线程不等待越过预算的 HTTP 回包。"""

    def __init__(self, feed, target):
        self.feed = feed
        self.t = target
        self.deadline = target - ISSUE - 1500
        self.cancel = Event()
        self.lock = Lock()
        self.snapshots = []
        self.ranks = None

    def __enter__(self):
        self.task = self.feed.workers.submit(self._refresh)
        return self

    def __exit__(self, *args):
        self.cancel.set()
        self.task.cancel()

    def _wait(self, earliest):
        now, u = self.feed.clock()
        while now - u < earliest:
            if self.feed.stop.is_set() or self.cancel.wait(min(0.5, (earliest - now + u) / 1000)):
                return False
            now, u = self.feed.sync()
        now, u = self.feed.sync()
        return not self.feed.stop.is_set() and now + u + 350 < self.deadline

    def _refresh(self):
        self.feed.budget.deadline = self.deadline
        try:
            for offset in (24000, 14000, 9000):
                report = {}
                try:
                    if not self._wait(self.t - offset):
                        break
                    fees = self.feed.current(report)
                    now, u = self.feed.clock()
                    if now + u >= self.deadline:
                        raise Rejected("费率读取截止")
                except (ValueError, KeyError, TypeError, ArithmeticError, IndexError) as exc:
                    fees, report = None, {"error": _reason(exc)}
                with self.lock:
                    if self.cancel.is_set():
                        return
                    self.snapshots.append((fees, report))
                    ranks = self.ranks
                if (
                    offset == 14000
                    and ranks
                    and fees
                    and len(costs(fees, ranks, self.t)) == len(ranks)
                ):
                    break
        finally:
            self.feed.budget.deadline = None

    def finish(self, ranks):
        with self.lock:
            self.ranks = tuple(ranks)
        error = None
        try:
            now, u = self.feed.clock()
            self.task.result(timeout=max(0, self.deadline - now - u) / 1000)
        except TimeoutError:
            error = "截止"
        except Rejected as exc:
            error = _reason(exc)
        with self.lock:
            self.cancel.set()
            snapshots = self.snapshots.copy()
        if error or not snapshots:
            snapshots.append((None, {"error": error or "截止"}))
        return self.evaluate(ranks, snapshots)

    def evaluate(self, ranks, snapshots):
        current, failures, attempts = {}, {}, []
        conflicts = set()
        for fees, report in snapshots:
            if fees is None:
                attempts.append({"error": report["error"]})
                continue
            if report["received"] + report["uncertainty"] >= self.deadline:
                attempts.append({"error": "截止"})
                continue
            # 新响应中的缺行、坏行或更旧时间不能用上一份数据补齐。
            for name in ranks:
                old, new = current.get(name), fees.get(name)
                if (
                    old
                    and new
                    and (
                        new.exchange_ms < old.exchange_ms
                        or (
                            new.exchange_ms == old.exchange_ms
                            and (
                                new.funding_ms,
                                new.next_funding_ms,
                                new.min_funding_rate,
                                new.max_funding_rate,
                            )
                            != (
                                old.funding_ms,
                                old.next_funding_ms,
                                old.min_funding_rate,
                                old.max_funding_rate,
                            )
                        )
                    )
                ):
                    conflicts.add(name)
            current = {k: v for k, v in fees.items() if k not in conflicts}
            failures = {k: v for k, v in report["rejected"].items() if k in ranks}
            failures.update(dict.fromkeys(conflicts, "时点或上界冲突"))
            ages = [report["ages"][k] for k in ranks if k in report["ages"]]
            target_ages = [self.t - fees[k].exchange_ms for k in ranks if k in fees]
            valid = costs(current, ranks, self.t, gaps=failures)
            attempts.append(
                {
                    "receivedMs": report["received"],
                    "rows": report["rows"],
                    "maxTargetAgeMs": max(target_ages, default=None),
                    "maxAgeMs": max(ages, default=None),
                    "minAgeMs": min(ages, default=None),
                    "valid": len(valid),
                    "missing": len(ranks) - len(valid),
                    "gaps": dict(Counter(failures.values())),
                }
            )
        extra = costs(current, ranks, self.t, gaps=failures)
        return (
            current,
            extra,
            {
                "costReads": attempts,
                "validCosts": len(extra),
                "missingCosts": len(ranks) - len(extra),
                "costGaps": dict(Counter(failures.values())),
            },
        )
