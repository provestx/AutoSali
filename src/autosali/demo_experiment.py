"""ProvMO 同权重虚拟实验。固定用途与独立本机推理器，不装载外部代码或历史目标。"""

import json
import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from .demo_history import WEIGHTS
from .demo_session_signal import Forecast
from .market import DAY, HOUR, candle
from .okx.wire import Rejected, now_ms
from .updates.inference import probability
from .updates.payload import PIN, decode, read, require, sha, trusted

# 与获准的独立实验用途逐字节核对过的版本标识。禁止根据包内自述获取权限。
CONTRACT = "b4835bc5f08b8855868b263d948e78871d8294c3edcc3cdb2d6ce4aa8caeea28"
MANIFEST = "368a958c654cdf59038eb6432c5bf1b3738de4738709b0109427c85244951491"
REFERENCE_ENGINE = "5014e5e5cab69178276bec4aabcc78b35b1cd3a0a16a35b53cabed47c859ce81"
SYMBOL = "BTC-USDT-SWAP"
PATH = "/api/v5/market/history-candles"
NAME = "okx-demo-24h-v1"
ENTRY_MS = 300_000
FIXED = {
    "schema": "provmo.okx_demo.input.v1",
    "venue": "OKX",
    "environment": "okx_demo",
    "bar": "1H",
    "virtual_funds": True,
    "user_opt_in": True,
    "personal_noncommercial": True,
    "x-simulated-trading": "1",
    "source": PATH,
    "instId": SYMBOL,
}


def encoded(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("ascii")


def iso(stamp):
    return (
        datetime.fromtimestamp(stamp / 1000, UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def target(at):
    return (at // DAY + 1) * DAY


def identity(t):
    return {
        "experiment": NAME,
        "venue": "OKX",
        "instId": SYMBOL,
        "target_start_utc": iso(t),
        "model_sha256": WEIGHTS,
    }


def forecast_key(t):
    return sha(encoded(identity(t)))


def _weights(home):
    from .updates import unified

    pin = unified.state(home)
    if pin == unified.PACKAGE:
        return unified.cached(home)["daily"]
    require(pin is None, "24 小时预测已停用")
    root = home / "updates"
    folder = root / "models" / PIN
    require(home.is_absolute() and not any(p.is_symlink() for p in (root, folder.parent, folder)))
    require(decode(read(root / "state.json", 131072)).get("model") == PIN)
    trusted(read(folder / "package.zip", 2 * 1024 * 1024), PIN)
    trusted(read(folder / "manifest.json", 131072), MANIFEST)
    raw = read(folder / "model.json", 131072)
    trusted(raw, WEIGHTS)
    model = decode(raw)
    require(model["purpose"] == "offline_history_only" and model["version"] == "0.1")
    return model


# 滚动观察与正式日频契约分开。两者都以真实的 1H 成交线组成 24h 输入。
SHADOW = {**FIXED, "schema": "autosali.okx_demo.hourly_shadow.v1"}


def shadow_target(at):
    return (at // HOUR + 1) * HOUR


def shadow_key(t):
    return sha(encoded({**identity(t), "experiment": SHADOW["schema"]}))


def _inputs(req, start):
    return _window(req, start, target(start), FIXED)


def _shadow_inputs(req, start):
    t = shadow_target(start)
    require(t % DAY != 0)
    return _window(req, start, t, SHADOW)


def _window(req, start, t, schema):
    require(type(req) is dict and set(req) == set(schema) | {"received_utc_ms", "candles"})
    require(all(type(req[k]) is type(v) and req[k] == v for k, v in schema.items()))
    received = req["received_utc_ms"]
    require(
        type(received) is int and 10**12 <= received < 10**13 and t - HOUR <= received <= start < t
    )
    rows = req["candles"]
    require(type(rows) is list and len(rows) == 25)
    for row in rows:
        require(type(row) is list and len(row) == 9 and row[8] == "1")
        require(type(row[0]) is str and re.fullmatch("[0-9]{13}", row[0]))
        require(
            all(
                type(x) is str and re.fullmatch(r"[0-9]{1,28}(?:\.[0-9]{1,28})?", x)
                for x in row[1:8]
            )
        )
        bar = candle(row, SYMBOL, HOUR)
        size, base, quote = map(Decimal, row[5:8])
        require(bool(size) == bool(base) == bool(quote))
        if base:
            require(bar.low * Decimal(".99999") <= quote / base <= bar.high * Decimal("1.00001"))
    ordered = sorted(rows, key=lambda row: int(row[0]))
    require([int(row[0]) for row in ordered] == list(range(t - 26 * HOUR, t - HOUR, HOUR)))
    return t, tuple(row[4] for row in ordered), sha(encoded({**req, "candles": ordered}))


def _infer(home, req):
    # 子进程与父进程共用同一台机器的单调轴。时钟不进入模型输入或外部控制协议。
    base = os.environ.get("AUTOSALI_WORKER_UTC")

    def instant():
        if base is None:
            return now_ms()
        at = int(base) + time.monotonic_ns() // 1_000_000
        require(abs(at - now_ms()) < 30000)
        return at

    start = instant()
    shadow = req.get("schema") == SHADOW["schema"]
    t, closes, digest = (_shadow_inputs if shadow else _inputs)(req, start)
    key = shadow_key(t) if shadow else forecast_key(t)
    p = probability(_weights(home), [float(x) for x in closes])
    end = instant()
    require(start <= end < t and type(p) is float and 0 <= p <= 1)
    return {"generated": end, "t": t, "key": key, "request": digest, "p": p}


def _run(home, req, clock=None):
    try:
        raw = encoded(req)
        require(len(raw) <= 32768)
        env = {"AUTOSALI_ENV": "demo"}
        if clock is not None:
            env["AUTOSALI_WORKER_UTC"] = str(clock() - time.monotonic_ns() // 1_000_000)
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-m", "autosali.demo_experiment", str(home)],
            cwd=home,
            env=env,
            input=raw,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=True,
        )
        require(0 < len(result.stdout) <= 1024)
        return decode(result.stdout)
    except (ValueError, OSError, subprocess.SubprocessError, RecursionError):
        raise Rejected("实验模型或适用窗口未核实，禁止使用旧概率") from None


def check_model(home):
    require(_run(home, None) == {"contract": CONTRACT, "model": WEIGHTS, "release": PIN})


def shadow_prediction(home, rows, received, *, fixture, clock=None):
    """仅生成隔离的风险观察记录，不构造可执行 Forecast 或正式预测记录。"""
    req = {**SHADOW, "candles": rows, "received_utc_ms": received}
    clock = clock or now_ms
    start = clock()
    t, closes, digest = _shadow_inputs(req, start)
    output = _run(home, req, clock)
    p, generated = output["p"], output["generated"]
    require(output["t"] == t and output["key"] == shadow_key(t) and output["request"] == digest)
    require(type(generated) is int and start <= generated <= clock() < t)
    require(type(p) is float and 0 <= p <= 1)
    return {
        "kind": "risk",
        "predictionKind": "hourly_shadow",
        "trainingEligible": False,
        "result": "skip",
        "reason": "滚动观察仅供研究，不进入日频委托或训练。",
        "instId": SYMBOL,
        "model": "ProvMO 0.1",
        "modelDigest": PIN,
        "modelSha256": WEIGHTS,
        "manifestSha256": MANIFEST,
        "dataSource": "fixture" if fixture else "okx_public_history_candles_1H",
        "signalAt": t,
        "targetStart": t,
        "targetEnd": t + DAY,
        "receivedAt": received,
        "generatedAt": generated,
        "forecastKeySha256": shadow_key(t),
        "requestSha256": digest,
        "inputStart": t - 26 * HOUR,
        "inputEnd": t - 2 * HOUR,
        "inputEndExclusive": t - HOUR,
        "inputSha256": sha(encoded(closes)),
        "inputCloses": list(closes),
        "probabilityUp": format(Decimal(str(p)), "f"),
        "referencePx": closes[-1],
    }


def predict(home, rows, received, *, clock=None):
    # 调用方只传适配器刚收到的成交 K 线，命令行与控制协议不接收任何行情或时钟。
    req = {**FIXED, "candles": rows, "received_utc_ms": received}
    clock = clock or now_ms
    start = clock()
    t, closes, digest = _inputs(req, start)
    output = _run(home, req, clock)
    p, generated = output["p"], output["generated"]
    require(output["t"] == t and output["key"] == forecast_key(t) and output["request"] == digest)
    require(
        type(generated) is int
        and start <= generated <= clock() < t
        and type(p) is float
        and 0 <= p <= 1
    )
    signal = Forecast(SYMBOL, t, p, Decimal(closes[-1]), WEIGHTS, closes)
    # 与独立适配器相同的事件摘要。参考引擎与真正运行的本地读取器分别记录。
    record = {
        **identity(t),
        "schema": "provmo.okx_demo.forecast.v1",
        "name": "ProvMO",
        "version": "0.1",
        "mode": "okx_demo_only",
        "environment": "okx_demo",
        "virtual_funds": True,
        "real_funds_allowed": False,
        "validation": "not_independently_validated",
        "independent": False,
        "experiment_sha256": CONTRACT,
        "source_release_sha256": PIN,
        "engine_sha256": REFERENCE_ENGINE,
        "source": PATH,
        "bar": "1H",
        "received_utc_ms": received,
        "features_from_utc": iso(t - 26 * HOUR),
        "features_until_utc": iso(t - HOUR),
        "target_until_utc": iso(t + DAY),
        "label_not_before_utc": iso(t + DAY),
        "forecast_key_sha256": forecast_key(t),
        "input_sha256": digest,
        "status": "ok",
        "reason": "valid_demo_window",
        "probability_up_24h": p,
        "generated_utc_ms": generated,
        "generated_utc": iso(generated),
    }
    return signal, {
        "experimentSha256": CONTRACT,
        "manifestSha256": MANIFEST,
        "forecastKeySha256": forecast_key(t),
        "receivedAt": received,
        "requestSha256": digest,
        "recordSha256": sha(encoded(record)),
        "generatedAt": generated,
        "readerSha256": sha(read(Path(__file__).parent / "updates" / "inference.py", 131072)),
    }


def main():
    try:
        require(len(sys.argv) == 2)
        home = Path(sys.argv[1])
        raw = sys.stdin.buffer.read(32769)
        require(0 < len(raw) <= 32768 and raw.isascii())
        req = decode(raw)
        if req is None:
            _weights(home)
            out = {"contract": CONTRACT, "model": WEIGHTS, "release": PIN}
        else:
            out = _infer(home, req)
        sys.stdout.buffer.write(encoded(out))
        return 0
    except Exception:  # noqa: BLE001  不输出私有路径、环境或原始行情。
        return 1


if __name__ == "__main__":
    sys.exit(main())
