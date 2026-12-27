"""只读 ProvMO 研究输出。冻结包内没有交易规则，输出也不携带下单权限。"""

import math
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .market import HOUR, candle
from .models import Candle
from .okx.wire import Rejected, check_symbol
from .updates.inference import probability
from .updates.payload import PIN, decode, read


@dataclass(frozen=True, slots=True)
class Forecast:
    symbol: str
    at_ms: int
    probability_up: float
    close: Decimal
    upper: Decimal
    lower: Decimal
    atr: Decimal


def frozen_weights(home: Path) -> dict:
    """只读已安装且经独立摘要钉住的 0.1。每次重验副本，不切换、不更新。"""
    # 延后导入，避免本机控制服务与更新器互相导入。
    from .updates.manager import Manager

    space = home / "updates"
    folder = space / "models" / PIN
    if space.is_symlink() or folder.parent.is_symlink():
        raise Rejected("模型目录异常，已停止推理")
    if decode(read(space / "state.json", 131072)).get("model") != PIN:
        raise Rejected("请先核实已安装的 ProvMO 0.1")
    return Manager.verify_copy(folder, PIN)["model"]


def closed_hours(symbol: str, at_ms: int, rows: list) -> list[Candle]:
    """按 K 线的开盘时间对齐。只允许额外的历史行和本小时未完成行。"""
    check_symbol(symbol)
    if type(at_ms) is not int or at_ms <= 26 * HOUR or at_ms % HOUR:
        raise Rejected("推理时间须对齐 UTC 整点")
    found = {}
    for row in rows:
        bar = candle(row, symbol, HOUR)
        if bar.start_ms == at_ms and not bar.confirmed:
            continue
        if not bar.confirmed or bar.end_ms > at_ms:
            raise Rejected("小时行情未确认或来自未来")
        if found.setdefault(bar.start_ms, bar) != bar:
            raise Rejected("同一小时收到冲突行情")
    try:
        return [found[at_ms - index * HOUR] for index in range(26, 0, -1)]
    except KeyError:
        raise Rejected("最新小时行情过期或推理窗口有缺口") from None


def forecast(weights: dict, symbol: str, at_ms: int, rows: list) -> Forecast:
    bars = closed_hours(symbol, at_ms, rows)
    # 签名指定 t-26h … t-2h（按开盘时间），最后一根 t-1h 只用于独立行情判断。
    p = probability(weights, [float(bar.close) for bar in bars[:-1]])
    if not math.isfinite(p) or not 0 <= p <= 1:
        raise Rejected("模型输出不在概率范围内")
    previous = bars[-25:-1]
    ranges = [
        max(bar.high - bar.low, abs(bar.high - prev.close), abs(bar.low - prev.close))
        for prev, bar in zip(bars[-15:-1], bars[-14:], strict=True)
    ]
    return Forecast(
        symbol,
        at_ms,
        p,
        bars[-1].close,
        max(bar.high for bar in previous),
        min(bar.low for bar in previous),
        sum(ranges) / len(ranges),
    )
