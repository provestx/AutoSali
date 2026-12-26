"""管理端参数仅用于前段研究进程。没有账户、密钥、下单开关或自定义路径字段。"""

from autosali.okx.wire import Rejected

OPTIONS = {
    "group": tuple(t + str(i) for t in "ABC" for i in (1, 2, 3)),
    "score": (70, 75, 80),
    "length": (72, 168),
    "penalty": (10, 20),
    "capBps": (10, 20, 30, 50),
    "adds": (0, 1, 2, 4),
    "refresh": (6, 24, 168),
    "confirmations": (1, 2),
}


def validate(value) -> dict:
    if (
        not isinstance(value, dict)
        or value.keys() != OPTIONS.keys()
        or any(
            type(value[key]) is not type(values[0]) or value[key] not in values
            for key, values in OPTIONS.items()
        )
    ):
        raise Rejected("参数超出离线候选矩阵")
    return value.copy()
