"""把已核对的预测和持仓估值对齐到本格每个标的。仅传递数值，不授予交易权限。"""

from math import isfinite

from autosali.strategies.contract import encode
from autosali.updates.payload import require, sha

from .forecast_group import ForecastGroup
from .pair_review import Journal

CONTRACT = {
    "tail_probability": {"tail_any": "ratio", "tail_source": "source"},
    "exit_probability_nullable": {"exit_risk": "ratio?"},
    "capacity_q10_usdt": {"capacity_q10_usdt_0": "USDT", "capacity_q10_usdt_5": "USDT"},
    "position_value_bp": {"value_bp": "bp"},
    "position_memory_bp": {"memory_bp": "bp"},
    "hedge_eligibility": {"hedge": "bool"},
    "notional_limit_usdt": {"c31_usdt": "USDT"},
    "liquidity_and_rank": {"adv": "USDT", "q15": "USDT", "short_score": "bp", "width": "width_bp"},
}


def valid(v, unit):
    if unit == "bool":
        return type(v) is bool
    if unit == "source":
        return type(v) is str and 0 < len(v) <= 64
    if v is None:
        return unit == "ratio?"
    if type(v) not in (int, float) or not isfinite(v):
        return False
    if unit in ("ratio", "ratio?"):
        return 0 <= v <= 1
    return unit == "bp" or v >= 0


def supplement(
    *, selection, groups, roster, target_ms, now_ms, input_sha256, journal, forecasts, marks
):
    """调用方先完成原件校验和逐头比对。摘要只用于防止后续传递时换组或错位。"""
    require(
        type(journal) is Journal
        and type(roster) is tuple
        and roster
        and roster == tuple(sorted(set(roster)))
        and type(selection) is tuple
        and len(selection) == 4
        and not journal.pending
        and not journal.residual,
        "缺少组合、名单或未决保护",
    )
    fields = {key: unit for row in CONTRACT.values() for key, unit in row.items()}
    out = []
    for symbol, g, p, m in zip(roster, groups, forecasts, marks, strict=True):
        require(
            type(g) is ForecastGroup
            and g.receipt.input_sha256 == input_sha256
            and g.receipt.symbol == symbol == p["inst_id"] == m["inst_id"]
            and p["minute"] == m["minute"] == target_ms // 60000,
            "补充估值的目标、名单或输入不符",
        )
        g.require_current(
            target_ms=target_ms, now_ms=now_ms, uncertainty_ms=g.receipt.uncertainty_ms
        )
        require(
            set(m) == {"inst_id", "minute", "value_bp", "memory_bp", "hedge", "c31_usdt"}
            and not (set(m) & set(p) - {"inst_id", "minute"}),
            "补充估值覆盖预测字段",
        )
        values = p | m
        require(all(valid(values[k], unit) for k, unit in fields.items()), "估值单位或数值错误")
        out.append({"symbol": symbol, **{k: values[k] for k in fields}})
    context = [selection, input_sha256, target_ms, sha(journal.checkpoint())]
    return tuple(out), sha(encode([context, fields, [sorted(row.items()) for row in out]]))
