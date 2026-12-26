"""独立子进程。只能读取前段数据，既不调用私有接口，也不更新冻结试验。"""

import json
import os
import sys
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from autookx.market import DAY
from autookx.research.dataset import Baseline, build
from autookx.research.execution import Config
from autookx.research.limits import GROUPS
from autookx.research.run import Trial
from autookx.research.suite import encode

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
        encode(run(Path(os.environ["AUTOOKX_ARCHIVE"]), request["params"], request["grid"] is True))
    )
