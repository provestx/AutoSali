"""离线组装和核对通用模块。不会签名、上传或修改当前选择。"""

import argparse
import json
from pathlib import Path

from autosali.strategies import modules as m
from autosali.strategies.contract import encode
from autosali.updates.payload import decode, require, sha


def read(path):
    raw = path.read_bytes()
    doc = decode(raw)
    require(raw == encode(doc), "须使用规范原件，禁止重写后沿用旧摘要")
    return doc


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--module", type=Path)
    parser.add_argument("--policy", type=Path)
    parser.add_argument("--grant", type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--previous-sha")
    parser.add_argument("--message", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    a = parser.parse_args()
    grant = a.grant is not None
    require((grant and not a.module and not a.policy) or (not grant and a.module and a.policy))
    schema, label = (
        ("forecast.grants.v1", m.MODEL) if grant else ("strategy.registry.v1", m.STRATEGY)
    )
    doc = (
        m._index(a.previous.read_bytes(), a.previous_sha, schema)
        if a.previous
        else {"schema": schema, "scope": m.SCOPE, "revision": 0, "entries": [], "revoked": []}
    )
    row = read(a.grant) if grant else {"module": read(a.module), "policy": read(a.policy)}
    doc["revision"] += 1
    doc["entries"].append(row)
    keys = [m.check_entry(x, grant) for x in doc["entries"]]
    require(len(keys) == len(set(keys)), "发行身份冲突")
    raw = encode(doc)
    require(len(raw) <= 524288)
    m._index(raw, sha(raw), schema)
    line = label + ": " + sha(raw)
    if a.message:
        body = a.message.read_text()
        require(body.count(label) == 1 and line in body.splitlines(), "提交正文摘要不一致")
    if a.out.exists():
        require(a.out.read_bytes() == raw, "已有目录与候选不一致")
    else:
        with a.out.open("xb") as f:
            f.write(raw)
    print(
        json.dumps(
            {
                "ok": True,
                "messageChecked": bool(a.message),
                "signatureChecked": False,
                "revision": doc["revision"],
                "line": line,
                "identity": keys[-1],
                "entry": sha(encode(row if grant else row["module"])),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
