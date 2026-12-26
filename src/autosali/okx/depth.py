"""历史 L2 样本回放。快照覆盖，增量按价格替换，零量删除。"""

import bisect
from dataclasses import dataclass
from decimal import Decimal as D

from autosali.models import Side

from .wire import Rejected, check_symbol, number, timestamp


@dataclass(frozen=True, slots=True)
class Execution:
    quantity: D
    average: D | None
    last: D | None


class Depth:
    def __init__(self, symbol: str):
        self.symbol = check_symbol(symbol)
        self.at_ms = 0
        self.prices = {"bids": [], "asks": []}
        self.levels = {"bids": {}, "asks": {}}

    def update(self, frame: dict):
        action = frame.get("action")
        stamp = timestamp(frame.get("ts"))
        if (
            stamp < self.at_ms
            or frame.get("instId") != self.symbol
            or action not in ("snapshot", "update")
        ):
            raise Rejected("盘口时间倒序、产品错配或未知事件")
        if not self.at_ms and action != "snapshot":
            raise Rejected("缺少初始快照")
        if action == "snapshot":
            self.prices = {"bids": [], "asks": []}
            self.levels = {"bids": {}, "asks": {}}
        self.at_ms = 0
        for key in ("bids", "asks"):
            rows = frame.get(key)
            if not isinstance(rows, list):
                raise Rejected("深度结构异常")
            prices = self.prices[key]
            levels = self.levels[key]
            for row in rows:
                if len(row) != 3:
                    raise Rejected("历史深度字段数不符")
                px = number(row[0], positive=True)
                qty = number(row[1])
                if not qty:
                    if px in levels:
                        prices.pop(bisect.bisect_left(prices, px))
                        del levels[px]
                else:
                    if px not in levels:
                        bisect.insort(prices, px)
                    levels[px] = qty
            if not prices:
                raise Rejected("单侧盘口为空")
        if self.prices["asks"][0] <= self.prices["bids"][-1]:
            raise Rejected("档位交叉，须重新获取完整快照")
        self.at_ms = stamp

    def best(self) -> tuple[D, D]:
        if not self.at_ms:
            raise Rejected("盘口未就绪")
        return self.prices["bids"][-1], self.prices["asks"][0]

    def walk(self, side: Side, quantity: D, limit: D | None) -> Execution:
        self.best()
        if not isinstance(side, Side) or quantity <= 0 or (limit is not None and limit <= 0):
            raise Rejected("模拟撮合参数无效")
        key = "asks" if side == Side.LONG else "bids"
        prices = self.prices[key] if side == Side.LONG else reversed(self.prices[key])
        amount = cost = D(0)
        last = None
        for p in prices:
            if limit is not None and side * (p - limit) > 0:
                break
            fill = min(quantity - amount, self.levels[key][p])
            amount += fill
            cost += fill * p
            last = p
            if amount == quantity:
                break
        return Execution(amount, cost / amount if amount else None, last)
