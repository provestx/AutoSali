"""已核实公告记录。未收录、标题或发布时间变化时保留待复核状态。"""

import json
from functools import lru_cache
from hashlib import sha256
from pathlib import Path


@lru_cache(maxsize=1)
def reviewed() -> dict:
    return json.loads(Path(__file__).with_name("reviewed_notices.json").read_text())


def lookup(entry: dict) -> dict | None:
    review = reviewed().get(entry["链接"])
    if (
        review
        and entry.get("公布时间") == review["公布毫秒"]
        and sha256(entry["标题"].encode()).hexdigest() == review["标题摘要"]
    ):
        return review
    return None


def quarantined(at: int) -> frozenset[str]:
    # 已确认下架、延期和疑似重上市合约均不凭状态 live 自动放行。
    return frozenset(
        s for item in reviewed().values() if item["公布毫秒"] <= at for s in item["涉及合约"]
    )
