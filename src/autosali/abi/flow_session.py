"""正式模拟配对决策接口。只消费宿主独立实收，任何返回值都没有委托权限。"""

from dataclasses import replace
from threading import Lock

from autosali.strategies.contract import encode
from autosali.updates.payload import require

from . import flow_install, flow_runtime
from .flow_receipts import ReceiptStore
from .forecast_group import REVIEW
from .pair_review import review


class PairSession:
    """每场单独创建。进入目标格前完成下载与装载，逐格计算不访问网络或账户。"""

    def __init__(self, *, version, manifest, clock, archive, roster, labels, exclusions=None):
        self.materials = flow_install.installed(version=version, manifest=manifest)
        self.kernel = flow_install.kernel()
        self.clock = clock
        self.store = ReceiptStore(
            archive,
            materials=self.materials,
            clock=clock,
            roster=roster,
            forecasts=lambda _: (),
            labels=labels,
            exclusions=exclusions,
        )
        self._lock = Lock()
        self._published = None
        self._last = 0

    def warm(self, target_ms, prefix, *, history_pin):
        """仅用于新场次。提供前 95 格实际成交额及独立摘要。重启须使用之前已保存的状态。"""
        require(not self._last and self.materials.binding.valid(target_ms), "估值起点不适用")
        weight = self.materials.entries[2]["artifactSha256"]
        return encode(self.kernel.warm(weight, target_ms, prefix, history_pin))

    def record(self, packet, *, expected_history, expected_keys):
        """没有成熟历史时仍持续记录预测，不能由此生成开仓意图。"""
        groups = flow_runtime.observe(
            self.materials,
            packet,
            expected_history=expected_history,
            expected_keys=expected_keys,
            kernel=self.kernel,
            clock=self.clock,
        )
        return replace(self.store, forecasts=lambda _: groups).record(packet["target_ms"])

    def ingest(self, t, *, expected_forecast):
        return self.store.ingest(t, expected_forecast=expected_forecast)

    def issue(
        self, journal, packet, *, expected_history, expected_keys, prior, prior_pin, expected
    ):
        """T 前只登记完整预测和风险记录。调用方在外部保存返回的原件摘要与连续估值。"""
        with self._lock:
            t = packet["target_ms"]
            require(t > self._last, "重复或倒退的目标格")
            self._published = None
            proof = dict(expected_history=expected_history, expected_keys=expected_keys)
            window = flow_runtime.prepare(self.materials, journal, packet, **proof)
            receipts = self.store.receipts(window=window, expected=expected)
            result = flow_runtime.forecast(
                self.materials,
                journal,
                packet,
                **proof,
                kernel=self.kernel,
                clock=self.clock,
                prior=prior,
                prior_pin=prior_pin,
                receipts=receipts,
                synthetic=False,
            )
            pin = replace(self.store, forecasts=lambda _: result.groups).record(t)
            now, u = self.clock()
            require(now + u < t, "登记迟到，本格只保留保护")
            self._last = t
            self._published = result
            return pin, result.next_state

    def decide(self, *, journal, inventory, quotes, limits, additional_bps, force_exit=frozenset()):
        """按实收时钟一次性消费。未决、保护不足或证据缺失时先移交保护。"""
        with self._lock:
            now, u = self.clock()
            require(type(now) is type(u) is int and 0 <= u <= 1001, "校准时钟异常")
            args = dict(
                inventory=inventory, quotes=quotes, limits=limits, now_ms=now, force_exit=force_exit
            )
            result = self._published
            if (
                result is None
                or not result.target_ms <= now - u
                or now + u >= result.target_ms + REVIEW.step
            ):
                return review(journal, None, **args)
            self._published = None
            return flow_runtime.decide(
                self.materials, result, journal=journal, additional_bps=additional_bps, **args
            )
