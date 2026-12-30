"""仅解码通过审批链的冻结分量。无脚本加载、网络、写入、模型选择或下单。"""

import math
import re

from autosali.updates.payload import decode, require, trusted


def _finite(obj):
    if isinstance(obj, dict):
        return all(_finite(v) for v in obj.values())
    if isinstance(obj, list):
        return all(_finite(v) for v in obj)
    return not isinstance(obj, float) or math.isfinite(obj)


def _members(layout, coefficients, index):
    """原文摘要必须包含逐件的换行等字节，不能把重新编码结果当作原文。"""
    require(
        type(layout) is dict
        and type(coefficients) is dict
        and type(index) is dict
        and layout
        and set(index) == set(coefficients) == {name + ".json" for name in layout},
        "成员与布局不符",
    )
    out = {}
    for name, keys in layout.items():
        require(
            re.fullmatch(r"[A-Za-z0-9_-]{1,80}", name)
            and type(keys) is list
            and keys
            and all(type(k) is str and k for k in keys)
            and len(set(keys)) == len(keys),
            "成员布局错误",
        )
        file = name + ".json"
        text = coefficients[file]
        require(type(text) is str)
        raw = text.encode()
        trusted(raw, index[file])
        obj = decode(raw)
        require(
            type(obj) is dict and set(keys) <= obj.keys() and _finite(obj), "成员结构或数值无效"
        )
        out[name] = obj
    return out
