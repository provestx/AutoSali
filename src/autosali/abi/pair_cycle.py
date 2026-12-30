"""只在合成场次内连接整组签发、逐格配对策略与持久库存。没有交易所接口。"""

from dataclasses import dataclass, replace
from decimal import Context, Decimal, localcontext

from autosali.updates.payload import sha

from .forecast_group import ForecastGroup
from .pair_review import Change, Inventory, Limits, Quote


@dataclass(frozen=True)
class Frame:
    target_ms: int
    now_ms: int
    groups: tuple[ForecastGroup, ...]
    inventory: Inventory
    quotes: tuple[Quote, ...]
    limits: Limits


@dataclass(frozen=True)
class Valuation:
    """逐格、逐组、按宿主实际可执行量重算。优势相对保留原组合，附加成本不含宿主已计项。"""

    target_ms: int
    input_sha256: str
    checkpoint: str
    changes: tuple[Change, ...]
    advantage_usdt: Decimal
    additional_cost_usdt: Decimal


def priced(result, frame, state, value_change):
    if result.action not in ("OPEN", "INCREASE"):
        return result

    def block(reason):
        return replace(result, action="PROTECT_ONLY", reason=reason, state=state, changes=())

    if not callable(value_change):
        return block("配对增量未估值")
    checkpoint = sha(state.checkpoint())
    try:
        value = value_change(frame, checkpoint, result.changes)
    except Exception:  # noqa: BLE001
        return block("配对估值异常")
    if not (
        type(value) is Valuation
        and value.target_ms == frame.target_ms
        and value.input_sha256 == frame.groups[0].receipt.input_sha256
        and value.checkpoint == checkpoint
        and value.changes == result.changes
        and all(
            type(v) is Decimal
            and v.is_finite()
            and v.adjusted() < 24
            and v.as_tuple().exponent >= -24
            for v in (value.advantage_usdt, value.additional_cost_usdt)
        )
        and value.additional_cost_usdt >= 0
    ):
        return block("配对估值错格、库存或可执行量不符")
    with localcontext(Context(prec=192)):
        cost = sum((c.cost_usdt for c in result.changes), value.additional_cost_usdt)
        if value.advantage_usdt <= cost:
            return replace(
                block("相对续持的增量收益不足以覆盖成本"),
                action="RETAIN" if state.positions else "FLAT",
            )
    return result
