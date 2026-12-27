"""应用使用独立本机进程。标准输入一次请求，标准输出只含进度和脱敏结果。"""

import json
import os
import sys
from contextlib import redirect_stdout, suppress
from pathlib import Path

from autosali.control.server import directory
from autosali.local import VERSION, exclusive
from autosali.okx.wire import Rejected, check_environment

from .manager import Manager
from .payload import decode, require, version
from .reads import RetryableReadError


def emit(**fields):
    print(json.dumps(fields, ensure_ascii=False, allow_nan=False), file=sys.__stdout__, flush=True)


def perform(request):
    check_environment()
    home = directory()
    channel = request.get("channel")
    require(channel in ("software", "model"))
    with exclusive(home, "update.lock"):
        manager = Manager(home, Path.cwd(), lambda s: emit(step=s))
        try:
            message, offer = manager.execute(request)
            sample = request["sample"] if request["op"] == "predict" else None
            emit(ok=True, message=message, offer=offer, state=manager.report(sample=sample))
            return 0
        except Exception as exc:  # noqa: BLE001  未知异常均折叠，禁止输出远端内容
            message = (
                str(exc)
                if isinstance(exc, Rejected)
                else "操作未完成。请核查压缩包、可用空间、文件权限及安装版本。"
            )
            # 写入结果不明时，绝不因补记失败事件再次覆盖本机状态。
            if isinstance(exc, Rejected) and request.get("op") not in (
                "status",
                "predict",
                "verifyAccess",
            ):
                with suppress(OSError, ValueError):
                    manager.commit(channel, "操作未完成 · " + message)
            retryable = (
                isinstance(exc, RetryableReadError)
                and channel == "software"
                and request.get("op") == "install"
                and not request.get("file")
                and request.get("offer") == manager.state.get("softwareOffer")
            )
            if retryable:
                message += "。可以重新确认安装，届时将再次核对发布记录。"
            emit(ok=False, message=message, state=manager.report(), retryable=retryable)
            return 1


def terminal(recover=False):
    check_environment()
    home = directory()
    with exclusive(home, "update.lock"):
        manager = Manager(home, Path.cwd(), print)
        if recover:
            target = manager.report().get("previousSoftware")
            require(target, "没有已核对的上一版")
            if input(f"将先备份，再恢复 {target} 的启动标记。输入 REVERT 确认  ") == "REVERT":
                result, _ = manager.execute(
                    {"op": "revert", "channel": "software", "confirmed": True}
                )
                print(result, manager.report()["installedPath"])
            return 0
        message, offer = manager.execute({"op": "check", "channel": "software"})
        print(message)
        if version(offer["version"]) <= version(VERSION):
            print("当前已是最新版本。")
            return 0
        print(manager.state["softwareSummary"])
        print("已核对发布提交", offer["commit"], "将自动校验 SHA-256", offer["digest"])
        if input("将下载、校验、备份并并排安装，不自动启动。输入 INSTALL 确认  ") != "INSTALL":
            return 0
        result, _ = manager.execute(
            {
                "op": "install",
                "channel": "software",
                "confirmed": True,
                "offer": offer,
            }
        )
        print(result, manager.report()["installedPath"])
        return 0


def main():
    os.umask(0o077)
    interactive = sys.argv[1:] in (["--terminal"], ["--recover"])
    try:
        if interactive:
            return terminal(sys.argv[1] == "--recover")
        with redirect_stdout(sys.stderr):
            return perform(decode(sys.stdin.buffer.read(16384)))
    except Exception as exc:  # noqa: BLE001  不返回私有路径、原始数据或接口诊断
        message = (
            str(exc) if isinstance(exc, Rejected) else "更新服务不可用，请核对安装目录与文件权限。"
        )
        if interactive:
            print(message, file=sys.stderr)
        else:
            emit(ok=False, message=message)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
