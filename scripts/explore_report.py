"""读取离线冻结的对账序列，向标准输出写 JSON。"""

import argparse
import json
from pathlib import Path

from autosali.explore_report import report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("input", type=Path)
    cli.add_argument("--sha256", required=True)
    for k in ("start", "stop", "step"):
        cli.add_argument("--" + k, type=int, required=True, help="UTC 毫秒")
    args = cli.parse_args()
    result = report(
        args.input.read_bytes(), args.sha256, start=args.start, stop=args.stop, step=args.step
    )
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
