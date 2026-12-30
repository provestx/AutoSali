"""同刻独立母集、四期输出与数据来源约束。"""

from dataclasses import asdict
from decimal import Decimal

from autosali.updates.payload import fields, require, sha

from .contracts import symbols
from .cross_section import FundingCalendar
from .forecast_group import (
    HORIZONS,
    REVIEW,
    validate_group,
)
from .market_input import MINUTE, encode

_SUFFIXES = tuple(str(h // 60) for h in HORIZONS)
_FIELDS = (
    "minute",
    "inst_id",
    "adv",
    "q15",
    "exit_risk",
    "tail_any",
    "tail_source",
    "btc_rank_known",
    "width",
    "short_score",
    "capacity_q10_usdt_0",
    "capacity_q10_usdt_5",
    *(
        k + s
        for s in _SUFFIXES
        for k in ("prob", "direction", "mean", "lo", "q50_", "hi", "q50_raw", "projected", "event")
    ),
)


def history_pin(target_ms, expected_ids, prior_unavailable, calendars):
    """从独立历史目录、首个可用分钟和预先确定的日历算出锚点，勿从待验窗口自证。"""
    names = symbols(expected_ids)
    require(
        REVIEW.accepts(target_ms)
        and tuple(sorted(names)) == names
        and all(type(d) is dict and tuple(d) == names for d in (prior_unavailable, calendars)),
        "历史名单、上市掩码或结算日历不全",
    )
    history = []
    for name in names:
        n, c = prior_unavailable[name], calendars[name]
        require(
            type(n) is int and 0 <= n <= 5760 and (c is None or type(c) is FundingCalendar),
            "上市前缀或日历格式错误",
        )
        history.append((name, n, None if c is None else asdict(c)))
    return sha(encode([target_ms, history]))


def _number(value):
    require(
        type(value) in (Decimal, float, int)
        and (type(value) is not int or value.bit_length() <= 107),
        "内核数值类型异常",
    )
    d = value if type(value) is Decimal else Decimal(str(value))
    require(
        d.is_finite() and -48 <= d.as_tuple().exponent and d.adjusted() < 32, "内核数值非有限或越界"
    )
    return d


def _head(row, receipt, spec, h):
    k = str(h // 60)
    direction = row["direction" + k]
    projected = row["projected" + k]
    require(
        type(direction) is int
        and direction in (-1, 1)
        and type(projected) is bool
        and 0 <= _number(row["event" + k]) <= 1,
        "预测方向、投影或事件概率异常",
    )
    low, mid, high = spec.quantile_sources
    return {
        "symbol": receipt.symbol,
        "input_sha256": receipt.input_sha256,
        "target_ms": receipt.target_ms,
        "horizon_seconds": h,
        "end_ms": receipt.target_ms + h * 1000,
        "direction": direction == 1,
        "decisionScore": int(direction == 1),
        "projected": projected,
        **{
            dest: format(_number(row[src + k]), "f")
            for src, dest in (
                ("prob", "pUp"),
                ("mean", "returnBps"),
                ("lo", "q05Bps"),
                ("q50_", "q50Bps"),
                ("hi", "q95Bps"),
                ("q50_raw", "rawQ50Bps"),
            )
        },
        "sources": {
            "direction": "mean.sign",
            "pUp": spec.probability_source,
            "returnBps": spec.mean_source,
            "q05Bps": low,
            "q50Bps": mid + (".projected" if projected else ""),
            "q95Bps": high,
        },
    }


def _group(row, receipt, spec):
    fields(row, *_FIELDS)
    t = receipt.target_ms
    require(
        type(row["minute"]) is int
        and row["minute"] == t // MINUTE
        and type(row["inst_id"]) is str
        and row["inst_id"] == receipt.symbol,
        "内核错格、错币或乱序",
    )
    require(
        type(row["btc_rank_known"]) is bool
        and row["tail_source"] == ("B9" if row["btc_rank_known"] else "B3")
        and (row["exit_risk"] is None or 0 <= _number(row["exit_risk"]) <= 1)
        and 0 <= _number(row["tail_any"]) <= 1
        and all(
            _number(row[k]) >= 0
            for k in ("adv", "q15", "width", "capacity_q10_usdt_0", "capacity_q10_usdt_5")
        ),
        "附加风险或容量字段异常",
    )
    _number(row["short_score"])
    return validate_group(
        spec,
        receipt,
        {
            "scope": "offline",
            "trading_authority": False,
            "model_version": spec.model_version,
            "model_sha256": spec.model_sha256,
            "weight_revision": spec.weight_revision,
            "weight_sha256": spec.weight_sha256,
            "cutoff_ms": receipt.cutoff_ms,
            "issued_ms": receipt.issued_ms,
            "step_seconds": REVIEW.seconds,
            "next_review_ms": t + REVIEW.step,
            "expires_ms": min(t + REVIEW.step, spec.until_ms),
            "units": {
                "time": "unix_ms_utc",
                "horizon": "seconds",
                "pUp": "ratio",
                "return": "bps",
                "quantiles": "bps",
                "decisionScore": "class-only.v1",
            },
            "heads": [_head(row, receipt, spec, h) for h in HORIZONS],
        },
    )
