"""正式模拟配对决策接口。只消费宿主独立实收，任何返回值都没有委托权限。"""

from dataclasses import replace
from threading import Lock
from time import monotonic_ns, sleep

from autosali.strategies.contract import encode
from autosali.updates.payload import decode, require, trusted

from . import flow_install, flow_runtime
from .flow_receipts import ReceiptStore
from .forecast_group import REVIEW
from .pair_review import review


class PairSession:
    """每场单独创建。进入目标格前完成下载与装载，逐格计算不访问网络或账户。"""

    def __init__(
        self,
        *,
        version,
        manifest,
        clock,
        archive,
        roster,
        labels,
        exclusions=None,
        historical=False,
    ):
        self._historical = historical is True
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
        self._recorded = None
        self._valuation = None
        self._observed_input = None

    @property
    def published(self):
        return self._published

    def observed_input(self, t):
        require(self._observed_input and self._observed_input[0] == t, "观察名单目标错位")
        return self._observed_input[1]

    def _available(self, t, stamp, margin):
        # 在两个真实时间区间分离后才消费，不人为前推本机时钟。
        began = monotonic_ns()
        while True:
            now, u = flow_runtime.local_risk._clock(self.clock, t)
            delta = stamp + margin - (now - u)
            if delta <= 0:
                return
            require(
                now + delta + u < t and monotonic_ns() - began < 5_000_000_000, "观察回执已迟到"
            )
            sleep((delta + 1) / 1000)

    def warm(self, target_ms, prefix, *, history_pin):
        """仅用于新场次。提供前 95 格实际成交额及独立摘要。重启须使用之前已保存的状态。"""
        require(
            (not self._last or self._last + 96 * REVIEW.step <= target_ms)
            and self.materials.binding.valid(target_ms),
            "估值起点不适用",
        )
        weight = self.materials.entries[2]["artifactSha256"]
        return encode(self.kernel.warm(weight, target_ms, prefix, history_pin))

    def record(self, packet, *, expected_history, expected_keys):
        """没有成熟历史时仍持续记录预测，不能由此生成开仓意图。"""
        t = packet["target_ms"]
        self._recorded = self._valuation = None
        binding = self.materials.binding
        window, rows, groups = flow_runtime._observe(
            self.materials,
            packet,
            expected_history=expected_history,
            expected_keys=expected_keys,
            kernel=self.kernel,
            clock=self.clock,
        )
        require(binding == self.materials.binding, "观察期间组合变化")
        self._observed_input = (t, window.digest)
        r = groups[0].receipt
        self._available(t, r.received_ms, r.uncertainty_ms)
        pin = replace(self.store, forecasts=lambda _: groups).record(t)
        self._recorded = (pin, window, rows, groups, binding, expected_history, expected_keys)
        return pin

    def recorded_groups(self, pin):
        """只返回刚封存的不可变预测，不暴露内核、估值或交易状态。"""
        require(self._recorded and self._recorded[0] == pin, "无本格观察原件")
        return self._recorded[3]

    def advance(self, t, pin, prior, prior_pin):
        # 只推进观察估值，不依赖持仓、风险额度或签发成功。
        trusted(prior, prior_pin)
        require(self._recorded and self._recorded[0] == pin, "无本格观察原件")
        _, window, rows, _, binding, _, _ = self._recorded
        require(window.target_ms == t and binding == self.materials.binding, "观察组合错位")
        values, encoded = flow_runtime._advance(
            self.materials, self.kernel, window, rows, decode(prior)
        )
        self._valuation = (prior_pin, values, encoded)
        return encoded

    def ingest(self, t, *, expected_forecast):
        return self.store.ingest(t, expected_forecast=expected_forecast)

    def issue(
        self,
        journal,
        packet,
        *,
        expected_history,
        expected_keys,
        prior,
        prior_pin,
        expected,
        recorded_pin=None,
        history=None,
        check_journal=None,
    ):
        """T 前只登记完整预测和风险记录。调用方在外部保存返回的原件摘要与连续估值。"""
        with self._lock:
            t = packet["target_ms"]
            require(t > self._last, "重复或倒退的目标格")
            self._published = None
            proof = {"expected_history": expected_history, "expected_keys": expected_keys}
            require(
                not history or (self._historical and recorded_pin is not None), "未授权历史预热"
            )
            if recorded_pin is not None:
                trusted(prior, prior_pin)
                require(self._recorded and self._valuation, "本格尚未估值")
                pin, window, rows, groups, binding, history_digest, keys = self._recorded
                state_pin, values, encoded = self._valuation
                require(
                    pin == recorded_pin
                    and binding == self.materials.binding
                    and window.target_ms == t
                    and history_digest == expected_history
                    and keys == expected_keys
                    and state_pin == prior_pin,
                    "本格观察或估值来源变化",
                )
                receipts = self.store.receipts(window=window, expected=expected, history=history)
                anchor = receipts.anchors(t, flow_runtime.risk_key(self.materials, window))
                self._available(t, anchor.observed_ms, anchor.uncertainty_ms)
                # 观察与历史回执独立于持仓。仅在首次生成库存摘要前读取已核实的终态。
                if check_journal is not None:
                    journal = check_journal(journal)
                result = flow_runtime._evaluate(
                    self.materials,
                    journal,
                    window,
                    packet,
                    self.kernel,
                    self.clock,
                    None,
                    receipts,
                    False,
                    observed=(rows, groups, values, encoded),
                )
            else:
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
            self._committed = now
            self._published = result
            return pin, result.next_state

    def take_group(self, expected):
        with self._lock:
            now, u = self.clock()
            require(
                type(now) is type(u) is int
                and 0 <= u <= 1001
                and self._published is expected
                and expected.groups
                and all(not g.receipt.synthetic for g in expected.groups)
                and expected.target_ms <= now - u
                and now + u < expected.target_ms + 60000,
                "预测已消费或超时",
            )
            self._published = None
            return self._committed

    def decide(self, *, journal, inventory, quotes, limits, additional_bps, force_exit=frozenset()):
        """按实收时钟一次性消费。未决、保护不足或证据缺失时先移交保护。"""
        with self._lock:
            now, u = self.clock()
            require(type(now) is type(u) is int and 0 <= u <= 1001, "校准时钟异常")
            args = {
                "inventory": inventory,
                "quotes": quotes,
                "limits": limits,
                "now_ms": now,
                "force_exit": force_exit,
            }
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
