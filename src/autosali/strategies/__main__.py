"""原生策略组件的单请求入口，无通用命令、文件路径或模拟盘启动指令。"""

import os
import sys

from autosali.settings import Rejected, data_home
from autosali.updates.payload import decode, require

from .contract import INVALID, encode
from .library import StrategyLibrary


def main():
    os.umask(0o077)
    try:
        raw = sys.stdin.buffer.read(2049)
        require(not sys.argv[1:] and 0 < len(raw) <= 2048, INVALID)
        state = StrategyLibrary(data_home()).execute(decode(raw))
        reply = {"ok": True, "state": state}
    except Rejected as exc:
        reply = {"ok": False, "message": str(exc)}
    except Exception:  # noqa: BLE001  未知异常不可回显本机或远端数据
        reply = {"ok": False, "message": "策略操作失败，请检查版本、内容和本机目录权限。"}
    sys.stdout.buffer.write(encode(reply))
    return 0 if reply["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
