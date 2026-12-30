"""用本机安装目录在 -IBS 子进程中运行。标准输入依次为元数据、原包和可选单格历史请求。"""

import json
import resource
import sys
from pathlib import Path


def deny_external(event, _args):
    if event.startswith(("socket.", "subprocess.", "ctypes.", "os.exec", "os.spawn", "os.system")):
        raise PermissionError


def main():
    resource.setrlimit(resource.RLIMIT_CPU, (6, 7))
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (256 * 1024**2, 256 * 1024**2))
    sys.addaudithook(deny_external)
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from autosali.updates.historical import Replay
    from autosali.updates.payload import decode, require
    from autosali.updates.replay_contract import LIMIT, MAX_ROW, deployment, issue, validate

    data = sys.stdin.buffer
    offer = decode(data.readline(4096))
    require(type(offer["bytes"]) is int and 0 < offer["bytes"] <= LIMIT)
    mode = sys.argv[1]
    require(mode in ("historical", "deployment", "preview", "scheduled", "batch"))
    load = validate if mode == "historical" else deployment
    docs, report = load(data.read(offer["bytes"]), offer)
    row = data.read(MAX_ROW + 1)
    require(len(row) <= MAX_ROW)
    if mode == "batch":
        from autosali.updates.replay_contract import batch_clock

        batch = decode(row)
        require(1 <= len(batch["items"]) <= 256)
        clock = batch_clock(batch["clock"])
        report = {}
        for item in batch["items"]:
            name = item["request"]["primary"]["symbol"]
            require(name not in report)
            if clock.now() + clock.anchor.uncertainty >= item["request"]["target_start_ms"]:
                break
            try:
                report[name] = issue(
                    docs,
                    item["request"],
                    offer["digest"],
                    prefix_state=item["prefix"],
                    catalog=batch["catalog"],
                    clock=clock,
                )
            except (ValueError, ArithmeticError, TypeError, KeyError):
                report[name] = None
    elif mode in ("scheduled", "preview"):
        report = issue(docs, decode(row), offer["digest"], preview=mode == "preview")
    elif row:
        require(mode == "historical")
        report["example"] = Replay(docs).predict(decode(row))
    print(json.dumps(report, allow_nan=False))


if __name__ == "__main__":
    main()
