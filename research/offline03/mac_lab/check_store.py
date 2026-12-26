"""AutoSali · 通过独立目录验收 ProvMO。仅 --remote 使用现有 gh 会话读取指定文件。"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
REVISION = "b9bd541b6ed2d046a96b4b782db5023573b6bf2d"
FILE = "ProvMO-0.1.zip"
SAMPLE = "BTC-USDT-SWAP@2024-09-01"


def require(ok, why):
    if not ok:
        raise ValueError(why)


def probe(directory, remote=False):
    folder = directory / "测试 模型"
    bundle = BASE / FILE
    if not bundle.is_file():
        bundle = BASE.parent / "releases" / FILE
    require(bundle.is_file(), "找不到随附的离线样本包")
    calls = []

    def call(action, *parts, reject=False):
        cli = [
            sys.executable,
            "-I",
            "-S",
            "-B",
            str(BASE / "model_store.py"),
            "--store",
            str(folder),
            action,
        ]
        version = [] if action == "list" else ["--version", "0.1"]
        r = subprocess.run(
            [*cli, *version, *parts],
            cwd=directory,
            text=True,
            capture_output=True,
            timeout=90,
            check=False,
        )
        calls.append([action, r.returncode])
        if reject:
            require(
                r.returncode == 2 and not r.stdout and "拒绝" in r.stderr,
                "损坏样本未被拒绝",
            )
            return None
        require(r.returncode == 0, (action, r.stderr[:220]))
        return json.loads(r.stdout)

    require(call("list") == [], "测试目录不为空")
    review = call("review", str(bundle))
    require(not folder.exists() and not review["written"], "预览不应写盘")
    if remote:
        check = call("check", "--commit", REVISION)
        require(
            check.pop("commit") == REVISION and check == review and not folder.exists(),
            "指定提交与离线预览不一致",
        )
        imported = call("sync", "--commit", REVISION)
    else:
        imported = call("import", str(bundle))
    require(
        imported["state"] == "imported" and not imported["activated"],
        "应导入且保持未启用",
    )
    require((folder / FILE).read_bytes() == bundle.read_bytes(), "已保存的版本字节不同")
    require(
        call("import", str(bundle))["state"] == "already_present", "重复导入发生变更"
    )
    before = call("verify")
    details = call("details")
    require(
        details
        == {k: v for k, v in review.items() if k not in ("written", "local_state")},
        "本机详情与预览不一致",
    )
    score = call("evaluate")["scores"]
    require(score["candidate"] == details["rescored"]["candidate"], "独立复算评分不符")
    prediction = call("predict", SAMPLE)
    require(prediction["probability_up_24h"] == 0.479415122105, "历史预测不匹配")
    bad = directory / "bad-test.zip"
    bad.write_bytes(bundle.read_bytes()[:-1])
    call("import", str(bad), reject=True)
    require(
        call("verify") == before and len(call("list")) == 1, "拒绝损坏包后旧版本异常"
    )
    return {
        "system": platform.system(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "product": "AutoSali",
        "name": "ProvMO",
        "version": "0.1",
        "scope": "offline_history_only",
        "temporary_directory": True,
        "same_as_local_package": True,
        "remote_commit": REVISION if remote else None,
        "operations_exit_codes": calls,
        "release_sha256": before["sha256"],
        "model_sha256": before["model_sha256"],
        "activated": before["activated"],
        "verified_rows": score["eligible"],
        "heldout_brier": score["candidate"]["brier"],
        "sample": prediction,
        "retained_after_corrupt_input": True,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--remote", action="store_true", help="显式检查并同步已固定的私有 GitHub 模型包"
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="autosali-") as work:
        print(
            json.dumps(
                probe(Path(work), args.remote),
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
        )
