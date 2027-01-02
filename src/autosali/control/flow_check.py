"""默认只读核验，显式确认后才安装本机算子。独立进程不占管理事件循环，更新退出时可直接取消。"""

import asyncio
import json
import os
import re
import sys

from autosali.settings import Rejected
from autosali.updates import reads
from autosali.updates.delivery import SIGNATURE
from autosali.updates.model_source import AUTH, NO_CLI, SOURCE
from autosali.updates.payload import decode

TIMEOUT = 120
_VERSION = r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}"
_FIELDS = {
    "version": _VERSION,
    "commit": r"[0-9a-f]{40}",
    "manifest": r"[0-9a-f]{64}",
    "strategy": rf"[a-z][a-z0-9-]{{0,39}} {_VERSION}",
}
_ISSUES = {
    "没有可用的已安装版本": "flowMissing",
    AUTH: "flowAuth",
    NO_CLI: "flowAuth",
    reads.ACCESS: "flowAuth",
    reads.RATE: "flowRate",
    reads.TLS: "flowTLS",
    reads.CHANGED: "flowChanged",
    SOURCE: "flowSource",
    "已核验的模型版本发生变化，请重新检查": "flowChanged",
    "配对算子目录须归当前用户独占，未改动已有目录": "flowOperators",
    "配对算子目录不完整或含额外文件": "flowOperators",
    "配对原件或本机算子不可用，原会话与选择未变": "flowInternal",
    SIGNATURE: "flowSource",
    "签名提交缺少唯一模拟清单摘要": "flowSource",
    "当前模拟清单已撤销该版本、提交或原件": "flowRevoked",
}


class Failure(Rejected):
    def __init__(self, kind):
        super().__init__("配对操作未完成，请重新核验")
        self.kind = kind


def inspect(check):
    """只传固定类别。GitHub 回复、路径和异常原文均不返回给窗口。"""
    try:
        return {"flow": check()}
    except Rejected as exc:
        issue = _ISSUES.get(str(exc))
        if issue is None and str(exc).startswith("E_FLOW_RUNTIME "):
            issue = "flowOperators"
        if issue is None:
            issue = "flowNetwork" if isinstance(exc, reads.ReadError) else "flowContent"
        return {"issue": issue}


def parse(raw, *, local=False):
    try:
        if not 0 < len(raw) <= 1024:
            raise ValueError
        result = decode(raw)
        if (
            type(result) is dict
            and result.keys() == {"issue"}
            and result["issue"]
            in (
                *_ISSUES.values(),
                "flowOperators",
                "flowNetwork",
                "flowContent",
            )
        ):
            raise Failure(result["issue"])
        if type(result) is dict and result.keys() == {"flow"}:
            row = result["flow"]
            if (
                type(row) is dict
                and row.keys() == {*_FIELDS, "operators"}
                and type(row["operators"]) is bool
                and (not local or row["operators"])
                and all(
                    type(row[k]) is str
                    and re.fullmatch("" if local and k == "commit" else p, row[k])
                    for k, p in _FIELDS.items()
                )
            ):
                return result
    except Failure:
        raise
    except (ValueError, RecursionError):
        pass
    raise Failure("flowInternal")


def valid_lookup(mode, version):
    if mode == "local":
        return type(version) is str and (not version or re.fullmatch(_VERSION, version) is not None)
    return (mode == "installed" and version == "") or (
        mode in ("selected", "before")
        and type(version) is str
        and re.fullmatch(_VERSION, version) is not None
    )


async def run(install=None, *, lookup=None):
    env = {
        key: os.environ[key]
        for key in ("HOME", "AUTOSALI_HOME", "AUTOOKX_HOME")
        if key in os.environ
    }
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-IB",
        "-m",
        "autosali.control.flow_check",
        *(("--install", install["commit"], install["manifest"]) if install else ()),
        *(("--lookup", *lookup) if lookup else ()),
        env={**env, "PATH": os.defpath},
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        raw, _ = await asyncio.wait_for(proc.communicate(), TIMEOUT)
        if proc.returncode != 0:
            raise Failure("flowInternal")
        result = parse(raw, local=lookup is not None and lookup[0] == "local")
        if install and result["flow"] != {**install, "operators": True}:
            raise Failure("flowChanged")
        return result
    except TimeoutError:
        raise Failure("flowTimeout") from None
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()


if __name__ == "__main__":
    from autosali.abi.flow_install import check, install

    if len(sys.argv) == 1:
        reply = inspect(check)
    elif len(sys.argv) == 4 and sys.argv[1] == "--lookup" and valid_lookup(*sys.argv[2:]):
        reply = inspect(lambda: check(tuple(sys.argv[2:])))
    elif (
        len(sys.argv) == 4
        and sys.argv[1] == "--install"
        and re.fullmatch(_FIELDS["commit"], sys.argv[2])
        and re.fullmatch(_FIELDS["manifest"], sys.argv[3])
    ):
        reply = inspect(lambda: install(expected_commit=sys.argv[2], expected_manifest=sys.argv[3]))
    else:
        raise SystemExit(2)
    print(json.dumps(reply, allow_nan=False))
