"""用一次性 PostgreSQL 后台验收真实 Swift 客户端，不使用账户和历史库，联网核对须显式指定。"""

import argparse
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from autosali.demo_history import read_history
from autosali.demo_session_journal import Journal
from autosali.demo_session_signal import MODEL, research_decision
from autosali.local import cluster, connected, services
from autosali.okx.wire import now_ms
from autosali.settings import Rejected
from autosali.store import database
from autosali.updates.inference import probability
from autosali.updates.payload import PIN, decode, model, read, sha

ROOT = Path(__file__).resolve().parents[1]
MAC = ROOT / "macos"


def history(home):
    """仅复核已发布的历史位置。只输出计数和摘要，不导出权重、输入或单条预测。"""
    raw = read(home / "updates" / "models" / PIN / "package.zip")
    _, files = model(raw, PIN)
    weights = decode(files["model.json"])
    forecasts = []
    for row in decode(files["inputs.json"])["rows"]:
        day = datetime.fromtimestamp(row[1] // 1000, UTC).date().isoformat()
        value = probability(weights, row[3:]) if row[2] == "ok" else None
        forecasts.append([row[0] + "@" + day, row[2], value])
    gaps = [key for key, _, p in forecasts if p is None]
    assert len(forecasts) == 3000 and len(gaps) == 200
    for sample in (gaps[0], "BTC-USDT-SWAP@2026-12-27", "BTC-USDT-SWAP@2024-09-01x"):
        try:
            model(raw, PIN, sample=sample)
        except Rejected:
            continue
        raise AssertionError("不应接受缺失或越界样本")
    vector = json.dumps(forecasts, separators=(",", ":"), allow_nan=False).encode("ascii")
    print("已核对 2800 个历史预测、200 个缺口及日期边界，整组 SHA-256", sha(vector))


def observation(dsn, home, with_model):
    # 在一次性库中模拟资金。已导入的正式模型也只复算经摘要核验的历史样本。
    at = now_ms()
    # 仅在临时库插入已闭合的两笔合成成交，核对专页跨事件追踪与分项费用。
    decision = uuid4().hex
    events = [
        {"kind": "session", "state": "paused", "model": MODEL if with_model else None},
        {
            "kind": "account",
            "equity": "10000",
            "available": "8500",
            "upl": "0",
            "positions": [],
            "openOrders": 0,
            "stops": 0,
            "balanceAt": at,
        },
    ]
    for n, side in enumerate(("buy", "sell")):
        fields = {
            "instId": "BTC-USDT-SWAP",
            "side": side,
            "clOrdId": f"local{n}",
            "ordId": str(100 + n),
            "decisionId": decision,
        }
        events.insert(
            -1,
            {
                "kind": "order",
                **fields,
                "state": "filled",
                "ordType": "ioc",
                "reduceOnly": n == 1,
                "sz": "1",
                "accFillSz": "1",
            },
        )
        events.insert(
            -1,
            {
                "kind": "fill",
                **fields,
                "tradeId": str(900 + n),
                "fillTime": str(at - 3000 + n),
                "fillSz": "1",
                "fillPx": "100",
                "feeCcy": "USDT",
                "fee": "-0.05",
                "fillPnl": "0",
            },
        )
    events.insert(-1, {"kind": "risk", "instId": "ETH-USDT-SWAP", "reason": "本币未通过复核。"})
    if with_model:
        history(home)
        decision = read_history(home)
        assert decision == research_decision(home)
        assert decision.proposal is None and decision.forecast.probability_up == 0.479415122105
        events.append(
            {
                "kind": "decision",
                "model": MODEL,
                "decisionId": uuid4().hex,
                "modelDigest": PIN,
                "reason": decision.reason,
                "result": "research_only",
                **decision.forecast.evidence(now_ms(), historical=True, fixture=True),
            }
        )
    with database(dsn) as conn:
        journal = Journal(conn, "link-only", fixture=True)
        journal.acquire()
        try:
            journal.record(now_ms(), {"pending": None, "holding": None}, *events)
        finally:
            journal.release()


def check_export(home, with_model):
    target = home / "fixture.jsonl"
    assert target.stat().st_mode & 0o777 == 0o600
    *events, manifest = [json.loads(line) for line in target.read_text().splitlines()]
    assert manifest["kind"] == "manifest" and len(events) == 7 + int(with_model)
    assert sum(e["kind"] == "fill" for e in events) == 2
    assert all(e.get("clOrdId") not in {"local0", "local1"} for e in events)
    for item in [*events, manifest]:
        assert item["independent"] is False and item["a13Eligible"] is False
        assert item["source"] == "fixture"
    if with_model:
        (decision,) = [e for e in events if e["kind"] == "decision"]
        assert decision["predictionKind"] == "historical_replay" and decision["modelDigest"] == PIN
        assert len(decision["inputCloses"]) == 25
        assert decision["probabilityUp"] == "0.479415122105"


def main():
    parser = argparse.ArgumentParser()
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--model", type=Path, help="离线校验指定的 ProvMO 0.1 包")
    source.add_argument("--github", action="store_true", help="只读核对两个 GitHub 仓库并下载 0.1")
    args = parser.parse_args()
    subprocess.run(
        ["swift", "build", "--product", "AutoSaliLinkCheck", "-j", "3"], cwd=MAC, check=True
    )
    build = Path(
        subprocess.check_output(["swift", "build", "--show-bin-path"], cwd=MAC, text=True).strip()
    )
    with TemporaryDirectory(prefix="link-", dir=ROOT) as temp:
        home = Path(temp)
        (home / "test-only").touch()
        binary = build / "AutoSaliLinkCheck"
        with cluster(home) as dsn, services(home, dsn, "public", market=False):
            env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("AUTOOKX_", "AUTOSALI_", "PG"))
            }
            env["AUTOSALI_HOME"] = str(home)
            if args.github:
                env["AUTOSALI_CHECK_GITHUB"] = "1"
            if args.model:
                env["AUTOSALI_CHECK_PACKAGE"] = str(args.model.resolve())
            subprocess.run(
                [binary, home], env=env, cwd=ROOT, check=True, timeout=360 if args.github else 60
            )
            with_model = bool(args.model or args.github)
            observation(dsn, home, with_model)
            subprocess.run([binary, home, "--fixture"], env=env, cwd=ROOT, check=True, timeout=30)
            check_export(home, with_model)
        if connected(home) or (home / "pg16/postmaster.pid").exists():
            raise RuntimeError("测试后台未完全停止")
        print("已核对断开连接和临时服务退出")


if __name__ == "__main__":
    main()
