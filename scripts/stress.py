"""构造压力输入，核对候选网格的拒绝、缩量、保护时限和超限差额。无交易所通信。"""

import json
from collections import Counter
from dataclasses import replace
from decimal import Decimal as D
from itertools import product

from autosali.control.practice import DEMO_SYMBOL, initial, scenario
from autosali.market import HOUR
from autosali.models import Instrument, Side
from autosali.research.limits import GROUPS, Holding, limits
from autosali.risk.portfolio import Denied, Exposure, StudyLimits, Terms, allocate


def stress():
    stats = Counter()
    selected = Counter()
    residual = []
    instrument = Instrument("CASE-USDT-SWAP", D(1), D(1), D(1), D(".01"), D(125), 1)
    for side, line, score, floor, reserve, liquid, movement in product(
        Side,
        (90, 95),
        (89, 90, 94, 95),
        map(D, (".005", ".01", ".02")),
        map(D, (".1", ".2", ".3")),
        (1100, 2200, 3500, 7500),
        map(D, (".003", ".012", ".023")),
    ):
        stats["输入"] += 1
        # 反例估价模型，特意让极高杠杆与止损距离冲突。不能用于实际仓位。
        estimates = {
            k: D(100) * (1 - side * (D(1) / k - D(".005"))) for k in (1, 2, 5, 10, 20, 50, 100)
        }
        t = Terms(
            D(10000),
            D(liquid),
            D(100),
            D(".0005"),
            D(".01"),
            movement * 100,
            estimates,
            score >= line,
        )
        spec = StudyLimits("C", reserve, floor, 0, 2000)
        backup = 100 - side * D(".2")
        try:
            a = allocate(
                instrument,
                side,
                D(100),
                100 - side * D(".1"),
                backup,
                t,
                spec,
                Exposure(),
                Exposure(),
                D(0),
                D(100),
            )
        except Denied:
            stats["拒绝"] += 1
            continue
        margin = side * (backup - estimates[a.leverage]) - 100 * max(floor, movement)
        if (
            a.quantity > 100
            or a.exposure.normal > 50
            or a.exposure.backup > 100
            or margin < 0
            or a.exposure.margin + t.equity * reserve > t.available
            or a.leverage > 100
            or score < line
            and a.leverage == 100
        ):
            raise ValueError("风控条件被绕过")
        stats["接受"] += 1
        stats["缩量"] += int(a.quantity < 100)
        selected[a.leverage] += 1
        residual.append(margin)
    checks = []
    for timeout, danger in product((1000, 2000, 3000), (False, True)):
        b = initial()
        b.limits = replace(b.limits, protection_ms=timeout)
        scenario(b, "exercise", HOUR)
        start = HOUR + 1
        b.verify(DEMO_SYMBOL, None, start, liquidation=D(0), dynamic_buffer=D(1), mark=D(100))
        before = b.protection_action(DEMO_SYMBOL, start + timeout - 1, danger=danger)
        after = b.protection_action(DEMO_SYMBOL, start + timeout)
        actions = b.dispatch(start + timeout, {})
        if (
            (before == "只减仓退出") != danger
            or after != "只减仓退出"
            or len(actions) != 1
            or not actions[0].reduce_only
            or actions[0].quantity != 60
            or actions[0].ioc
        ):
            raise ValueError("保护失效未按预期退出")
        checks.append(
            {
                "时限毫秒": timeout,
                "危险行情": danger,
                "时限前一毫秒": before,
                "到期": after,
                "只减张数": 60,
            }
        )
    passive = {}
    for group in GROUPS:
        exposure = [
            Holding(chr(65 + i), D(q), D(100), D(1), D(20 + i), D(0))
            for i, q in enumerate((50, 40, 30, 20, 10))
        ]
        passive[group] = {
            str(p): limits(group, D(9000), exposure, p).targets
            for p in map(D, (".05", ".10", ".15"))
        }
    return {
        "类别": "构造压力输入，不代表交易所模拟或真实强平",
        "规模与缓冲": dict(stats),
        "研究杠杆档位分布": dict(sorted(selected.items())),
        "合格样本最小剩余价差": min(residual),
        "保护核对时限": checks,
        "九组超限目标余仓": passive,
        "结论": "未启用参数。压力价格、保证金和强平估价均为人为构造，不能据此批准高杠杆。",
    }


if __name__ == "__main__":
    print(json.dumps(stress(), default=str, ensure_ascii=False, indent=2))
