"""离线组装和核对通用模块。不会签名、上传或修改当前选择。"""

import argparse
import json
import re
from pathlib import Path

from autosali.abi.contracts import OPEN, symbols
from autosali.abi.demo_flow import OPERATORS
from autosali.strategies import modules as m
from autosali.strategies.contract import encode, semver
from autosali.updates.payload import decode, fields, require, sha


def read(path):
    raw = path.read_bytes()
    doc = decode(raw)
    require(raw == encode(doc), "须使用规范原件，禁止重写后沿用旧摘要")
    return doc


def check(row, grant):
    if grant:
        fields(
            row,
            "manifest",
            "model",
            "weights",
            "operators",
            "native",
            "provides",
            "sizing",
            "first",
            "until",
            "protocol",
        )
        require(
            all(re.fullmatch(m.PIN, row[k]) for k in ("manifest", "model", "weights"))
            and row["operators"] == sha(encode(OPERATORS))
            and row["protocol"] == m.PROTOCOL
            and type(row["first"]) is type(row["until"]) is int
            and 0 < row["first"] < row["until"] < 253402300800000
            and m.BASE <= m._strings(row["provides"]) <= set.union(*m.ENGINES.values())
            and {m.DEFAULT} <= m._strings(row["sizing"]) <= {m.DEFAULT, m.CASH},
            "授权能力不匹配",
        )
        symbols(row["native"])
        return row["manifest"]
    fields(row, "module", "policy")
    x = row["module"]
    fields(
        x,
        "schema",
        "id",
        "version",
        "minProtocol",
        "beforeProtocol",
        "predictions",
        "requires",
        "operations",
        "sizing",
        "engine",
        "policySha256",
    )
    rule = m.group_policy(row["policy"])
    require(
        x["schema"] == "strategy.module.v1"
        and rule.digest == x["policySha256"]
        and (rule.id, rule.version) == (x["id"], x["version"])
        and semver(x["minProtocol"]) <= semver(m.PROTOCOL) < semver(x["beforeProtocol"])
        and m._strings(x["requires"]) == m.FEATURES
        and m._strings(x["predictions"]) == m.ENGINES[x["engine"]]
        and {"open", "hold", "exit"} <= m._strings(x["operations"]) <= m.OPS
        and {m.DEFAULT}
        <= m._strings(x["sizing"])
        <= ({m.DEFAULT, m.CASH} if x["engine"] == "directional.v1" else {m.DEFAULT})
        and rule.targetBps <= 400
        and rule.universe == OPEN
        and rule.allowExtrapolation,
        "策略能力不匹配",
    )
    return rule.id, rule.version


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
    keys = [check(x, grant) for x in doc["entries"]]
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
