"""独立历史读取器。只接收本机安装根目录，不接受行情、账户、模型路径或命令。"""

import json
import subprocess
import sys
from pathlib import Path

from .demo_session_signal import RESEARCH_ONLY, Decision, Forecast, research_decision
from .okx.wire import Rejected, number
from .updates.payload import PIN, decode

WEIGHTS = "2205ac66739b58f21deadb44be8f6fc4ee16c6ab7dced2653ffaaaae0fcfa923"


def read_history(home: Path) -> Decision:
    """不传入凭据、控制连接、父进程环境或网络设置。结果只能构成历史观察。"""
    try:
        worker = subprocess.run(
            [sys.executable, "-I", "-B", "-m", "autosali.demo_history", str(home)],
            cwd=home,
            env={"AUTOSALI_ENV": "demo"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=True,
        )
        if not 0 < len(worker.stdout) <= 4096:
            raise ValueError
        pin, symbol, at, p, digest, closes = decode(worker.stdout)
        if (
            pin != PIN
            or digest != WEIGHTS
            or symbol != "BTC-USDT-SWAP"
            or type(at) is not int
            or at != 1725148800000
            or type(p) is not float
            or not 0 <= p <= 1
            or type(closes) is not list
            or len(closes) != 25
        ):
            raise ValueError
        values = [number(x, positive=True) for x in closes]
        return Decision(Forecast(symbol, at, p, values[-1], digest, tuple(closes)), RESEARCH_ONLY)
    except (ValueError, TypeError, OSError, subprocess.SubprocessError, RecursionError):
        raise Rejected("无法验证独立历史复算结果") from None


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        return 1
    try:
        decision = research_decision(Path(sys.argv[1]))
        if decision.proposal is not None:
            return 1
        f = decision.forecast
        print(
            json.dumps(
                [PIN, f.symbol, f.at_ms, f.probability_up, f.model_sha256, f.inputs],
                allow_nan=False,
            )
        )
        return 0
    except Exception:  # noqa: BLE001  不回显本机资料或外部数据。
        return 1


if __name__ == "__main__":
    sys.exit(main())
