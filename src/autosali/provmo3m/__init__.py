"""仅本机的研究旁路。没有账户、委托或训练入口。"""

import hashlib
import json
import time
from datetime import UTC, datetime

SCHEMA = "provmo.3m.v1"
ROOT = "provmo-3m-v1"
SWAPS = ("BTC-USDT-SWAP", "ETH-USDT-SWAP")
PRODUCTS = SWAPS + tuple(x[:-5] for x in SWAPS)
PUBLIC = "public_live"
MINUTE = 60_000
STEP = 180_000
DAY = 86400000
NS = 1000000


def now():
    return time.time_ns() // NS


def clocks():
    return time.time_ns(), time.monotonic_ns()


def dayof(ms):
    return datetime.fromtimestamp(ms // 1000, UTC).date().isoformat()


def encode(row):
    return json.dumps(
        row, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True
    ).encode()


def digest(row):
    # RFC 8785 的受限输入域：ASCII 键，十进制字符串、安全整数、布尔和 null，无浮点格式歧义。
    def check(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if not k.isascii():
                    raise ValueError
                check(v)
        elif isinstance(x, list):
            for v in x:
                check(v)
        elif not (x is None or isinstance(x, str) or isinstance(x, int) and abs(x) < 2**53):
            raise ValueError

    check(row)
    return hashlib.sha256(encode(row)).hexdigest()


def missing(row, default="not_applicable"):
    reasons = row.setdefault("missingReasons", {})
    for k, v in row.items():
        if v is None:
            reasons.setdefault(k, default)
    return row
