"""只接收已对齐并按同一币池评估的五分钟结果。阈值的研究与动作分离。"""

from dataclasses import dataclass

PERIOD = 300_000
HOUR = 3_600_000
COOLDOWN = (0, HOUR, 4 * HOUR, 6 * HOUR)


def level_for(btc: int | None, pool: int | None) -> int | None:
    """输入为带方向的异常级别。缺失绝不当作正常。"""
    if btc is None or pool is None:
        return None
    if any(type(x) is not int or abs(x) > 3 for x in (btc, pool)):
        raise ValueError("异常等级超出范围")
    if btc == pool and abs(btc) == 3:
        return 3
    return min(2, max(abs(btc), abs(pool)))


@dataclass
class Breaker:
    level: int = 0
    started_ms: int = 0
    last_ms: int = -1
    normal_count: int = 0
    data_ok: bool = False

    def observe(self, at_ms: int, level: int | None) -> bool:
        """仅在首次升入二级或三级时通知调用方建立退出目标。"""
        if (
            type(at_ms) is not int
            or at_ms < 0
            or at_ms % PERIOD
            or (level is not None and (type(level) is not int or not 0 <= level <= 3))
        ):
            raise ValueError("熔断周期或等级无效")
        if at_ms <= self.last_ms:
            return False
        if at_ms != self.last_ms + PERIOD or level != 0:
            self.normal_count = 0
        self.last_ms, self.data_ok = at_ms, level is not None
        if level is None:
            return False
        if level > self.level:
            self.level, self.started_ms = level, at_ms
            return level >= 2
        if level == 0:
            self.normal_count = min(2, self.normal_count + 1)
            if (
                self.level in (1, 2)
                and self.normal_count == 2
                and at_ms >= self.started_ms + COOLDOWN[self.level]
            ):
                self.level = 0
        return False

    def recover(
        self, at_ms: int, *, reconciled_flat: bool, reviewed: bool, confirmed: bool
    ) -> None:
        if (
            self.level != 3
            or at_ms < self.started_ms + COOLDOWN[3]
            or not 0 <= at_ms - self.last_ms < PERIOD
            or not self.data_ok
            or self.normal_count < 1
            or not all(flag is True for flag in (reconciled_flat, reviewed, confirmed))
        ):
            raise ValueError("三级恢复须冷却、监测正常、核对空仓与挂单并二次确认")
        self.level = 0
