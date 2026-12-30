"""冻结分量训练档的只读核验。标签计算终点不证明实际收件、独立评估或发行资格。"""

import re

from autosali.settings import Rejected
from autosali.strategies.contract import encode
from autosali.updates.payload import decode, fields, require, trusted

from .forecast_group import HORIZONS, REVIEW
from .market_input import MINUTE

_PURGE = max(HORIZONS) * 1000


def _name(value):
    return type(value) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value)


def _hex(value, size=64):
    return type(value) is str and len(value) == size and re.fullmatch("[0-9a-f]+", value)


def _signal(value):
    return type(value) is int and 10**12 <= value < 10**13 and value % REVIEW.step == 0


def _segment(row, before):
    fields(row, "firstSignalMs", "lastSignalMs", "labelEndMs", "labelMinutes", "rows", "keysSha256")
    first, last = row["firstSignalMs"], row["lastSignalMs"]
    minutes, end = row["labelMinutes"], row["labelEndMs"]
    require(
        _signal(first)
        and _signal(last)
        and first <= last
        and type(minutes) is int
        and 1 <= minutes <= _PURGE // MINUTE
        and type(end) is int
        and end == last + minutes * MINUTE
        and type(row["rows"]) is int
        and 1 <= row["rows"] < 2**63
        and _hex(row["keysSha256"]),
        "E_GATE_EVIDENCE 训练或校准段的信号、标签、样本或键摘要无效",
    )
    # 短标签按自己的末端核对，同时仍受整组的双倍隔离约束。
    require(
        end + _PURGE <= before and last + 2 * _PURGE <= before,
        "E_GATE_EVIDENCE 分量未完成隔离",
    )


def verify(raw: bytes, *, digest: str, frozen_source_sha256: str, member_index_sha256: str) -> dict:
    """三个摘要均由上游独立固定。原文摘要还绑定同一成员内的全部分量及每段键清单。"""
    require(type(raw) is bytes and 0 < len(raw) <= 65536, "E_GATE_EVIDENCE 时点原件大小异常")
    trusted(raw, digest)
    try:
        data = decode(raw)
    except (ValueError, RecursionError):
        raise Rejected("E_GATE_EVIDENCE 时点原件格式错误") from None
    fields(
        data,
        "components",
        "memberSha256",
        "frozenSourceSha256",
        "purgeMs",
        "firstReplayMs",
        "lastUnscoredReplayMs",
        "calibrationAfterFusion",
        "scoredEvaluationEndMs",
        "sources",
    )
    first, last = data["firstReplayMs"], data["lastUnscoredReplayMs"]
    require(
        _hex(frozen_source_sha256)
        and data["frozenSourceSha256"] == frozen_source_sha256
        and type(data["purgeMs"]) is int
        and data["purgeMs"] == _PURGE
        and _signal(first)
        and _signal(last)
        and first <= last
        and data["calibrationAfterFusion"] is None
        and data["scoredEvaluationEndMs"] is None,
        "E_GATE_EVIDENCE 来源、隔离或未评分回放声明无效",
    )
    sources, members, parts = data["sources"], data["memberSha256"], data["components"]
    for table in (sources, members, parts):
        require(
            type(table) is dict and table and all(map(_name, table)), "E_GATE_EVIDENCE 清单异常"
        )
    for source in sources.values():
        fields(source, "commit", "weightsIndexSha256")
        require(
            _hex(source["commit"], 40) and _hex(source["weightsIndexSha256"]),
            "E_GATE_EVIDENCE 缺少分量来源",
        )
    require(all(map(_hex, members.values())), "E_GATE_EVIDENCE 成员摘要格式不符")
    trusted(encode(members), member_index_sha256)
    used = set()
    for part in parts.values():
        fields(part, "member", "fits", "calibration")
        member, fits, calibration = part["member"], part["fits"], part["calibration"]
        require(
            type(member) is str and member in members and type(fits) is list and fits,
            "E_GATE_EVIDENCE 分量未绑定原件或缺少训练段",
        )
        used.add(member)
        before = first
        keys = set()
        if calibration is not None:
            _segment(calibration, first)
            before = calibration["firstSignalMs"]
            keys.add(calibration["keysSha256"])
        for fit in fits:
            _segment(fit, before)
            require(fit["keysSha256"] not in keys, "E_GATE_EVIDENCE 分量内训练或校准重复用键")
            keys.add(fit["keysSha256"])
    require(used == members.keys(), "E_GATE_EVIDENCE 有冻结成员缺失分量时点")
    require(encode(data) == raw, "E_GATE_EVIDENCE 时点原件非规范编码")
    return data
