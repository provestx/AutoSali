"""只保留本地枚举、随机关联号和数值状态。禁止序列化异常及网络对象。"""

import re
from uuid import uuid4

import psycopg

from .demo_session_journal import LostControl
from .demo_session_receipts import RECEIPT_CHECKS
from .okx.account import ACCOUNT_CHECKS
from .okx.bills import BILL_CHECKS, SUBTYPES, TYPES
from .okx.demo import DemoError
from .okx.entry_checks import CHECKS as ENTRY_CHECKS
from .okx.wire import Endpoint, Rejected

CLOCK_FIELDS = ("faultRttMs", "faultOffsetMs", "faultSampleAgeMs")
CHECKS = (
    {
        "account_restricted": "模拟专户或持仓受限，须手动复核",
        "engine_upgrade": "欧易策略引擎升级中",
        "clock_rtt": "校时往返超过两秒，暂不使用此样本",
        "clock_expired": "校时样本已过期，需重新校时",
        "clock_window": "交易所时间超出签名窗口",
        "clock_offset": "服务器与本机时差超过一秒",
        "clock_consensus": "欧易校时样本不一致，等待重新采样",
        "clock_invalid": "校时响应时间戳无效",
        "clock_jump": "本机时钟发生跳变",
        "clock_auth": "交易所拒绝请求时间戳",
    }
    | ENTRY_CHECKS
    | ACCOUNT_CHECKS
    | BILL_CHECKS
    | RECEIPT_CHECKS
    | {
        "public_catalog": "公开合约清单无效",
        "public_expired": "公开合约清单时效未通过",
        "bar_format": "分钟线或响应结构无效",
        "bar_sequence": "分钟线时间戳缺失或重复",
    }
)
BILL_ENUMS = {"faultBillType": (*TYPES, "unknown"), "faultBillSubType": (*SUBTYPES, "unknown")}
STAGES = {
    "connect": "连接核验",
    "control": "执行权检查",
    "account": "账户快照",
    "receipt": "回执核对",
    "risk": "风险复核",
    "protect": "持仓与保护",
    "market": "行情扫描",
    "submit": "委托提交",
    "model": "模型评估",
    "bills": "账单同步",
    "session": "会话控制",
    "recheck": "只读复核",
    "database": "账本写入",
    "unknown": "未知阶段",
}
KINDS = {
    "network": "网络中断或服务不可用",
    "timeout": "请求超时",
    "rate_limit": "请求限频",
    "clock": "时钟偏差或校时失败",
    "protocol": "响应解析失败",
    "validation": "数据校验失败",
    "account": "账户配置核验失败",
    "balance": "资金核验失败",
    "unknown": "未知原因",
    "permission": "权限不足",
    "authentication": "认证失败",
    "ip": "访问白名单不符",
    "environment": "模拟环境不符",
    "redirect": "拒绝重定向",
    "rejected": "委托被拒",
    "not_found": "暂未查到委托",
    "duplicate": "委托号已存在",
    "paused": "执行已暂停",
    "database": "数据库异常",
    "control": "执行权丢失",
    "model": "模型不可用",
    "three_model": "三分钟模型未核实",
    "keychain": "钥匙串不可用",
    "missing": "配置缺失",
}
ROUTES = {e.name: e.value for e in Endpoint} | {
    "PLACE": "提交委托",
    "CANCEL": "撤单",
    "LOCAL": "本机",
}
TRANSIENT = {"network", "timeout", "rate_limit"}


def details(exc, stage, at, previous=None, *, pending=False):
    kind = "unknown"
    if isinstance(exc, LostControl):
        kind = "control"
        stage = "control"
    elif isinstance(exc, psycopg.Error):
        kind = "database"
    elif isinstance(exc, DemoError):
        kind = exc.kind if exc.kind in KINDS else "unknown"
    elif isinstance(exc, TimeoutError):
        kind = "timeout"
    elif isinstance(exc, Rejected):
        kind = "validation"
    elif isinstance(exc, (KeyError, ValueError, ArithmeticError, TypeError)):
        kind = "protocol"
    route, request, status = getattr(exc, "demo_trace", ("LOCAL", uuid4().hex, None))
    code = exc.code if isinstance(exc, DemoError) else None
    check = getattr(exc, "diagnostic", None)
    row = {
        "faultStage": stage if stage in STAGES else "unknown",
        "faultKind": kind,
        "faultEndpoint": route if route in ROUTES else "LOCAL",
        "faultHTTP": status if type(status) is int and 100 <= status <= 599 else None,
        "faultCode": code
        if isinstance(code, str) and re.fullmatch("[0-9]{1,5}(?:_[0-9]{1,4})?", code)
        else None,
        "faultCheck": check if isinstance(check, str) and check in CHECKS else None,
        "faultPending": bool(pending or getattr(exc, "unknown", False)),
    }
    if stage == "bills":
        for field, attr in (("faultBillType", "bill_type"), ("faultBillSubType", "bill_subtype")):
            value = getattr(exc, attr, None)
            if value in BILL_ENUMS[field]:
                row[field] = value
    same = (
        previous
        and not previous.get("faultRecovered")
        and all(previous.get(k) == v for k, v in row.items())
    )
    for k, v in getattr(exc, "clock_values", {}).items():
        if k in CLOCK_FIELDS and type(v) is int and abs(v) <= 86400000:
            row[k] = v
    return dict(
        row,
        faultRequestId=request
        if isinstance(request, str) and re.fullmatch("[0-9a-f]{32}", request)
        else uuid4().hex,
        faultFirst=previous["faultFirst"] if same else at,
        faultLast=at,
        faultCount=previous["faultCount"] + 1 if same else 1,
        faultRecovered=None,
    )


def message(row):
    detail = CHECKS.get(row["faultCheck"]) or KINDS[row["faultKind"]]
    if row["faultKind"] == "rejected" and row["faultEndpoint"] not in ("PLACE", "CANCEL"):
        detail = "只读请求被拒"
    return (
        STAGES[row["faultStage"]]
        + " · "
        + detail
        + ("，回执未决，禁止重发" if row["faultPending"] else "")
    )


def export(row):
    if (
        row.get("faultStage") not in STAGES
        or row.get("faultKind") not in KINDS
        or row.get("faultEndpoint") not in ROUTES
        or not isinstance(row.get("faultRequestId"), str)
        or not re.fullmatch("[0-9a-f]{32}", row["faultRequestId"])
    ):
        return {}
    allowed = ("faultStage", "faultKind", "faultEndpoint", "faultRequestId")
    out = {k: row[k] for k in allowed}
    for k in ("faultFirst", "faultLast", "faultCount", "faultRecovered", "faultRetryAt"):
        if type(row.get(k)) is int and 0 < row[k] < 253402300800000:
            out[k] = row[k]
    for k in CLOCK_FIELDS:
        if type(row.get(k)) is int and abs(row[k]) <= 86400000:
            out[k] = row[k]
    if type(row.get("faultHTTP")) is int and 100 <= row["faultHTTP"] <= 599:
        out["faultHTTP"] = row["faultHTTP"]
    if isinstance(row.get("faultCode"), str) and re.fullmatch(
        "[0-9]{1,5}(?:_[0-9]{1,4})?", row["faultCode"]
    ):
        out["faultCode"] = row["faultCode"]
    if row["faultStage"] == "bills":
        for key, allowed in BILL_ENUMS.items():
            if row.get(key) in allowed:
                out[key] = row[key]
    if isinstance(row.get("faultCheck"), str) and row["faultCheck"] in CHECKS:
        out["faultCheck"] = row["faultCheck"]
    if type(row.get("faultPending")) is bool:
        out["faultPending"] = row["faultPending"]
    return out
