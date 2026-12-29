"""发布前从本地可信索引验算 BCD 包。仅核对数据和已安装的读取器，不导入包内程序。"""

import argparse
import json
import re
from pathlib import Path

from autosali.updates.deployment import verify
from autosali.updates.payload import decode, read, require, sha, trusted, version
from autosali.updates.replay_contract import LIMIT
from autosali.updates.targets import DYNAMIC, renewal


def check(directory, digest, message):
    raw = read(directory / "current.json", 8192)
    trusted(raw, digest)
    index = decode(raw)
    rev = index["revision"]
    require(type(rev) is int and 2 <= rev <= 99999)
    label = f"ProvMO-Simulation-R{rev}-Index-SHA256"
    require(
        message.count(label) == 1 and f"{label}: {digest}" in message.splitlines(),
        "签名正文未唯一绑定索引",
    )
    v = index["version"]
    version(v)
    base = f"ProvMO-{v}-simulation-r{rev}"
    name = base + ".zip"
    require(
        index["product"] == "ProvMO"
        and index["build"] == base[7:]
        and index["filename"] == name
        and index["environment"] == "okx-demo"
        and index["realtime_inference"] is True
        and index["live_enabled"] is index["execution_enabled"] is False
        and index["files"][name] == index["sha256"]
        and index["horizon_seconds"] == 900,
        "发布身份、权限或时效不符",
    )
    for key in (name, base + ".weights.json", base + ".manifest.json"):
        trusted(read(directory / key, LIMIT), index["files"][key])
    offer = {
        "schema": index["schema"],
        "revision": rev,
        "version": v,
        "build": index["build"],
        "digest": index["sha256"],
        "bytes": index["bytes"],
        "first": index["valid_from_ms"],
        "until": index["valid_until_ms"],
        "targetPolicy": index.get("target_policy"),
        "modelSha256": index["files"][base + ".weights.json"],
        "manifestSha256": index["files"][base + ".manifest.json"],
    }
    if renewal(index):
        offer["renewal"] = index["renewal"]
    raw = read(directory / name, LIMIT)
    info = verify(raw, offer, offer["first"])
    require(info["runtime"] != DYNAMIC or index.get("target_policy"), "缺少开放候选契约")
    return {
        "ok": True,
        "digest": sha(raw),
        "messageChecked": True,
        "githubSignatureChecked": False,
        "verified": info["verified"],
        "runtime": info["runtime"],
        "openUniverse": info["openUniverse"],
        "first": info["first"],
        "until": info["until"],
        "orderAccess": False,
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--sha256", required=True)
    cli.add_argument("--message-file", required=True, type=Path)
    args = cli.parse_args()
    try:
        require(re.fullmatch("[a-f0-9]{64}", args.sha256))
        result = check(args.directory, args.sha256, read(args.message_file, 131072).decode())
    except (ValueError, KeyError, TypeError, OSError, ArithmeticError, RecursionError):
        result = {
            "ok": False,
            "code": "E_DEPLOYMENT",
            "message": "索引、摘要、签名正文、模型权限或已知向量未通过离线核验",
        }
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
