"""公开历史只能补模拟启动基线。永不构造 ForecastReceipt，不写入实收目录。"""

import re
from dataclasses import dataclass
from decimal import Decimal

from autosali.updates.payload import require, sha

from . import local_risk as risk
from .contracts import symbols
from .flow_receipts import _wire
from .forecast_group import REVIEW
from .group_host import _number


@dataclass(frozen=True, slots=True)
class Baseline:
    target: int
    manifest: str
    roster: bytes
    row: bytes
    proof: bytes | None
    pin: str

    def verify(self, t, material):
        require(
            self.target == t
            and self.manifest == material.digest
            and t >= material.first_replay_ms
            and self.pin
            == sha(
                _wire(
                    [
                        self.target,
                        self.manifest,
                        sha(self.roster),
                        sha(self.row),
                        sha(self.proof) if self.proof else None,
                    ]
                )
            ),
            "历史复算目标、来源或内容变化",
        )


def replay(pair, stamp, slot, clock, *, cache=None):
    """只把旧格确认截止之前的截面交给已核实算子，四期结果只进入风控评分。"""
    m = pair.materials
    w = slot.window
    require(
        REVIEW.accepts(stamp)
        and stamp >= m.first_replay_ms
        and w.target_ms == stamp
        and re.fullmatch("[0-9a-f]{64}", w.digest)
        and w.open_ms[-1] == stamp - 2 * risk.MINUTE,
        "历史格超出模型回放范围或使用了未到期输入",
    )
    names = symbols(w.rank_ids)
    labels = slot.labels
    require(
        set(names) == labels.keys() and len(names) >= 4 and tuple(sorted(names)) == names,
        "历史名单与标签不符",
    )
    key = None
    cached = None
    if cache is not None and slot.numeric_pin:
        from .demo_flow import OPERATORS, operators

        key = ["history-numeric-v1", m.digest, m.first_replay_ms, stamp, sorted(OPERATORS.items())]
        cached = cache.read(key, tuple[str, dict[str, dict[str, Decimal]]])
    if cached and cached[0] == slot.numeric_pin and tuple(cached[1]) == names:
        operators(pair.kernel)
        require(pair.kernel.p.BTC in names, "历史排名缺少基准")
        rows = [dict(cached[1][name], inst_id=name, minute=stamp // risk.MINUTE) for name in names]
    else:
        cached = None
        rows = slot.compute(pair.kernel, m)
    forecasts = {}
    for k, row in zip(names, rows, strict=True):
        require(row["inst_id"] == k and row["minute"] * risk.MINUTE == stamp, "历史复算错币或错格")
        for h in risk.PERIODS:
            require(
                0 <= _number(row["prob" + h]) <= 1
                and _number(row["lo" + h]) <= _number(row["q50_" + h]) <= _number(row["hi" + h]),
                "历史四期输出无效",
            )
        forecasts[k] = {
            "p": _number(row["prob15"]),
            "q05": _number(row["lo15"]),
            "q95": _number(row["hi15"]),
        }
    now, u = clock()
    at = slot.received_upper_ms
    require(
        type(at) is int and stamp + 120 * risk.MINUTE <= slot.labels_received_ms <= at <= now + u,
        "历史实收时间或标签成熟度异常",
    )
    roster = {"targetMs": stamp, "members": list(names), "excluded": slot.excluded}
    row = {"targetMs": stamp, "forecast": forecasts, "labels": labels, "receivedMs": at}
    proof = (
        {"targetMs": stamp, "excluded": slot.excluded, "receivedMs": at} if slot.excluded else None
    )
    # 与实时组共用缺标、全原始分母及最坏情形规则。接收时间为今天的真实读数。
    risk._group(roster, row, stamp, now + u, [proof] if proof else [])
    if key is not None and cached is None:
        # 只缓存已核对的四期数值。每次仍对新目录、时钟、标签和缺标证据重新评分。
        values = {
            name: {
                k + h: _number(result[k + h])
                for h in risk.PERIODS
                for k in ("prob", "lo", "q50_", "hi")
            }
            for name, result in zip(names, rows, strict=True)
        }
        cache.save(key, (slot.numeric_pin, values))
    row["history"] = {
        "schema": "autosali.public-replay.v1",
        "inputSha256": w.digest,
        "cutoffMs": stamp - risk.MINUTE,
        "computedUpperMs": now + u,
    }
    r, v, p = _wire(roster), _wire(row), _wire(proof) if proof else None
    pin = sha(_wire([stamp, m.digest, sha(r), sha(v), sha(p) if p else None]))
    return Baseline(stamp, m.digest, r, v, p, pin)
