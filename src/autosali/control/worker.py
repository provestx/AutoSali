"""独立子进程。只能读取前段数据，既不调用私有接口，也不更新冻结试验。"""

import json
import sys
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from autosali.market import DAY
from autosali.research.dataset import Baseline, build
from autosali.research.execution import Config
from autosali.research.limits import GROUPS
from autosali.research.run import Trial
from autosali.research.suite import encode
from autosali.settings import setting

from .params import validate


def run(root: Path, params: dict, grid: bool):
    p = validate(params)
    config = Config(
        p["group"],
        score=p["score"],
        length=p["length"],
        penalty=p["penalty"],
        max_adds=p["adds"],
        entry_cap=Decimal(p["capBps"]) / 10000,
    )
    tape = build(root, Baseline(p["refresh"], p["confirmations"]))
    return [
        Trial(tape, replace(config, group=group))
        .run(tape.start + 31 * DAY, tape.training_end)
        .summary
        for group in (GROUPS if grid else (config.group,))
    ]


if __name__ == "__main__":
    request = json.loads(sys.stdin.buffer.read(4096))
    sys.stdout.buffer.write(
        encode(
            run(Path(setting("AUTOSALI_ARCHIVE", "")), request["params"], request["grid"] is True)
        )
    )
