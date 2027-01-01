"""独立观察档。先保留当格预测，再按实收时钟核对到期标签，最终仅输出只读风险输入。

宿主负责固定已核实的 Materials、独立名单、观察回执、标签与缺标复核来源和校准钟。
两次录入返回的摘要须在本目录外独立保管。不能从待评数据反算期望摘要。
这里不发起网络请求，不为未知时钟、缺格或未成熟的标签生成替代记录。
"""

import os
import re
from collections.abc import Callable
from dataclasses import KW_ONLY, dataclass
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile

import msgspec

from autosali.settings import Rejected
from autosali.strategies.contract import encode
from autosali.updates.payload import read, require, sha, trusted

from . import local_risk as risk
from .contracts import symbols
from .demo_flow import DEMO, Materials
from .flow_runtime import risk_key
from .forecast_group import HORIZONS, REVIEW, ForecastGroup
from .market_input import FREEZE
from .replay_window import Window


@dataclass(frozen=True, slots=True)
class Roster:
    """预测前独立冻结的排名母集，不能以可交易子集或预测成功行反推。"""

    target_ms: int
    input_sha256: str
    members: tuple[str, ...]
    received_ms: int
    uncertainty_ms: int
    synthetic: bool


@dataclass(frozen=True, slots=True)
class Label:
    """观察评估端提交的实际收益（基点）。None 只能表示经独立核对的缺标。"""

    target_ms: int
    symbol: str
    horizon_seconds: int
    end_ms: int
    value_bps: Decimal | None
    received_ms: int
    uncertainty_ms: int
    synthetic: bool


@dataclass(frozen=True, slots=True)
class Exclusions:
    target_ms: int
    missing: dict[str, tuple[int, ...]]  # 各键缺失期限，秒，升序
    received_ms: int
    uncertainty_ms: int
    synthetic: bool


def _wire(value):
    # 直接写十进制 JSON 数字，不借道 float。
    return msgspec.json.Encoder(decimal_format="number", order="sorted").encode(value)


def _upper(row, t, floor):
    at, u = row.received_ms, row.uncertainty_ms
    require(
        type(row.target_ms) is int
        and row.target_ms == t
        and row.synthetic is False
        and type(at) is type(u) is int
        and 0 <= u <= 1001
        and floor <= at - u
        and at + u < 10**13,
        "E_GATE_CLOCK 实收时钟、期限、目标或来源不符",
    )
    return at + u


def _put(path, value):
    """只发布写完的原件。相同重送幂等，竞争者不能覆盖已经发布的原件。"""
    raw = _wire(value)
    require(len(raw) <= risk.LIMIT, "E_GATE_EVIDENCE 单格证据超限")
    try:
        with NamedTemporaryFile(dir=path.parent) as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
            try:
                os.link(f.name, path)
            except FileExistsError:
                require(read(path, risk.LIMIT) == raw, "E_GATE_BINDING 同格实收冲突")
    except OSError:
        raise Rejected("E_GATE_SIGNAL 观察档写入失败") from None
    return sha(raw)


def _get(path, pin):
    try:
        raw = read(path, risk.LIMIT)
    except OSError:
        raise Rejected("E_GATE_SIGNAL 缺少连续观察原件") from None
    trusted(raw, pin)
    return raw


def _outcomes(t, members, labels, exclusions):
    require(
        type(labels) is tuple and len(labels) == len(members) * len(HORIZONS),
        "E_GATE_EVIDENCE 四期标签不完整",
    )
    truth = {k: {} for k in members}
    clocks = {k: {} for k in members}
    latest = 0
    for row in labels:
        require(type(row) is Label, "E_GATE_EVIDENCE 未取得评估端标签")
        k, h = row.symbol, row.horizon_seconds
        require(
            type(k) is str
            and k in truth
            and type(h) is int
            and h in HORIZONS
            and type(row.end_ms) is int
            and row.end_ms == t + h * 1000,
            "E_GATE_BINDING 标签标的、期限或终点错配",
        )
        period = str(h // 60)
        require(period not in truth[k], "E_GATE_EVIDENCE 重复标签")
        latest = max(latest, _upper(row, t, row.end_ms))
        if row.value_bps is not None:
            require(type(row.value_bps) is Decimal, "E_GATE_EVIDENCE 标签须为十进制基点")
            risk._number(row.value_bps)
        truth[k][period] = row.value_bps
        clocks[k][period] = (row.received_ms, row.uncertainty_ms)
    gaps = {}
    for name, outcomes in truth.items():
        missing = tuple(h for h in HORIZONS if outcomes[str(h // 60)] is None)
        if missing:
            gaps[name] = missing
    if not gaps:
        return truth, clocks, latest, {}, None
    proof = risk._source(exclusions, (t,))
    require(
        len(gaps) < len(members)
        and type(proof) is Exclusions
        and type(proof.missing) is dict
        and proof.missing == gaps
        and all(type(h) is int for group in proof.missing.values() for h in group),
        "E_GATE_EVIDENCE 独立缺标证据与实际四期标签不符或整格不可评",
    )
    at = _upper(proof, t, latest)
    excluded = {
        name: {"reason": "missing-label", "periods": [str(h // 60) for h in periods]}
        for name, periods in gaps.items()
    }
    return truth, clocks, latest, excluded, {"targetMs": t, "receivedMs": at, "excluded": excluded}


@dataclass(frozen=True, slots=True)
class ReceiptStore:
    """path 为宿主预建的私有目录。所有来源回调仅按原目标 UTC 毫秒读取。"""

    path: Path
    _: KW_ONLY
    materials: Materials
    clock: Callable[[], tuple[int, int]]
    roster: Callable[[int], Roster]
    forecasts: Callable[[int], tuple[ForecastGroup, ...]]
    labels: Callable[[int], tuple[Label, ...]]
    exclusions: Callable[[int], Exclusions] | None = None

    def _profile(self, t):
        m = self.materials
        require(
            isinstance(self.path, Path)
            and self.path.is_absolute()
            and not self.path.is_symlink()
            and self.path.is_dir()
            and type(m) is Materials
            and REVIEW.accepts(t)
            and 10**12 <= t < 10**13,
            "E_GATE_BINDING 观察档目录、材料或目标无效",
        )
        binding = m.binding
        require(
            binding.scope == DEMO and binding.grid == REVIEW and binding.valid(t),
            "E_GATE_BINDING 观察组合未生效或用途不符",
        )
        trusted(m.drift, m.entries[2]["spec"]["evidence"]["driftPolicySha256"])
        return sha(encode(["flow-observation.v1", m.digest, binding.digests, sha(m.drift)]))

    def _path(self, profile, t, stage):
        return self.path / f"{profile}.{t}.{stage}.json"

    def record(self, t):
        """T 前记录观察模式的完整预测，无须先拥有风险窗口或策略决定。"""
        profile = self._profile(t)
        roster = risk._source(self.roster, (t,))
        require(
            type(roster) is Roster
            and type(roster.members) is tuple
            and _upper(roster, t, t - REVIEW.step) <= t - FREEZE,
            "E_GATE_BINDING 缺少冻结前独立名单",
        )
        names = symbols(roster.members)
        groups = risk._source(self.forecasts, (t,))
        require(type(groups) is tuple and len(groups) == len(names), "E_GATE_BINDING 预测缺行")
        now, u = risk._clock(self.clock, t)
        _, model, weights, _ = self.materials.entries
        values, clocks = {}, {}
        for name, group in zip(names, groups, strict=True):
            require(type(group) is ForecastGroup, "E_GATE_BINDING 需要观察模式的已核预测")
            r, spec = group.receipt, group.spec
            require(
                r.synthetic is False
                and r.target_ms == t
                and r.symbol == name
                and r.input_sha256 == roster.input_sha256
                and spec.source_scope == DEMO
                and spec.model_sha256 == model["artifactSha256"]
                and spec.model_version == model["version"]
                and spec.weight_sha256 == weights["artifactSha256"]
                and spec.weight_revision == f"{weights['version']}-r{weights['revision']}",
                "E_GATE_BINDING 禁止错格、模拟时钟、模型权重或名单错配",
            )
            head = group.require_current(target_ms=t, now_ms=now, uncertainty_ms=u)[0]
            values[name] = {"p": head.probability, "q05": head.q05_bps, "q95": head.q95_bps}
            clocks[name] = (r.issued_ms, r.received_ms, r.uncertainty_ms)
        require(self._profile(t) == profile, "E_GATE_BINDING 观察期间组件变化")
        return _put(
            self._path(profile, t, "forecast"),
            {
                "profile": profile,
                "targetMs": t,
                "members": names,
                "input": roster.input_sha256,
                "rosterClock": (roster.received_ms, roster.uncertainty_ms),
                "forecastClock": clocks,
                "forecast": values,
            },
        )

    def ingest(self, t, *, expected_forecast):
        """最长标签成熟后独立补齐该格。返回须在观察档外持久保存的逐格摘要。"""
        profile = self._profile(t)
        raw = _get(self._path(profile, t, "forecast"), expected_forecast)
        src = risk._load(raw, expected_forecast)
        require(src["targetMs"] == t and src["profile"] == profile, "E_GATE_BINDING 预测原件错位")
        labels = risk._source(self.labels, (t,))
        truth, clocks, latest, excluded, proof = _outcomes(
            t, src["members"], labels, self.exclusions
        )
        reading = risk._source(self.clock, ())
        require(self._profile(t) == profile, "E_GATE_BINDING 评估期间组件变化")
        require(
            type(reading) is tuple
            and len(reading) == 2
            and type(reading[0]) is type(reading[1]) is int
            and 0 <= reading[1] <= 1001
            and (proof["receivedMs"] if proof else latest) <= reading[0] - reading[1] < 10**13,
            "E_GATE_CLOCK 标签或缺标证据来自未来",
        )
        return _put(
            self._path(profile, t, "labels"),
            {
                "forecastPin": expected_forecast,
                "profile": profile,
                "targetMs": t,
                "labelClocks": clocks,
                "proof": proof,
                "roster": {"targetMs": t, "members": src["members"], "excluded": excluded},
                "row": {
                    "targetMs": t,
                    "receivedMs": latest,
                    "labels": truth,
                    "forecast": src["forecast"],
                },
            },
        )

    def receipts(self, *, window, expected, history=None):
        """由预先核验的本格 Window 和独立实收摘要表构造两次检查共用的不可变字节快照。"""
        require(
            type(window) is Window
            and type(window.digest) is str
            and re.fullmatch("[a-f0-9]{64}", window.digest)
            and type(expected) is dict
            and (history is None or type(history) is dict),
            "E_GATE_BINDING 缺少本格窗口或外部收件锚",
        )
        t = window.target_ms
        profile = self._profile(t)
        from .flow_history import Baseline

        pins = expected.copy()
        historical = {} if history is None else history.copy()
        require(
            not pins.keys() & historical.keys() and len(pins) + len(historical) == risk.COUNT,
            "E_GATE_BINDING 实收与历史不可重叠或少格",
        )
        rosters, rows, proofs = [], [], []
        for index in range(risk.COUNT):
            stamp = t - (1560 - 15 * index) * risk.MINUTE
            if stamp in historical:
                baseline = historical[stamp]
                require(type(baseline) is Baseline, "E_GATE_BINDING 历史来源不符")
                baseline.verify(stamp, self.materials)
                rosters.append(baseline.roster)
                rows.append(baseline.row)
                if baseline.proof is not None:
                    proofs.append(baseline.proof)
                continue
            require(stamp in pins, "E_GATE_BINDING 缺少连续 96 格独立摘要")
            raw = _get(self._path(profile, stamp, "labels"), pins[stamp])
            # 先验外部摘要，内部已录入的十进制原件直接串接，避免浮点转换或重排。
            doc = msgspec.json.decode(raw, type=dict[str, msgspec.Raw])
            require(
                msgspec.json.decode(doc["targetMs"]) == stamp
                and msgspec.json.decode(doc["profile"]) == profile,
                "E_GATE_BINDING 跨格或跨版本的实收原件",
            )
            _get(self._path(profile, stamp, "forecast"), msgspec.json.decode(doc["forecastPin"]))
            rosters.append(bytes(doc["roster"]))
            rows.append(bytes(doc["row"]))
            if bytes(doc["proof"]) != b"null":
                proofs.append(bytes(doc["proof"]))

        def array(items):
            value = b"[" + b",".join(items) + b"]"
            require(len(value) <= risk.LIMIT, "E_GATE_EVIDENCE 窗口原件超限")
            return value

        roster, records = array(rosters), array(rows)
        proof = array(proofs) if proofs else None
        key = risk_key(self.materials, window)
        require(self._profile(t) == profile, "E_GATE_BINDING 读取期间组件变化")
        now, u = risk._clock(self.clock, t)
        anchors = risk.Anchors(
            t,
            key,
            now,
            u,
            sha(self.materials.drift),
            sha(roster),
            sha(records),
            sha(proof) if proof else None,
            tuple(sorted(historical)),
        )

        def source(value):
            def get(stamp, digest):
                require((stamp, digest) == (t, key), "E_GATE_BINDING 风险窗口不能跨格复用")
                return value

            return get

        return risk.Receipts(
            source(anchors), source(roster), source(records), source(proof) if proof else None
        )
