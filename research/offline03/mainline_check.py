"""Read-only audit of the exact handoff. Only file contents from the pinned object are inspected."""

import ast
import csv
import io
import json
import subprocess
import tomllib
from decimal import Decimal

from core import PARTS, ROOT, require, sha, utc

HANDOFF = "a5219fa7939fd32f24d531268f44530ad64c0a9b"
FILES = [
    "pyproject.toml",
    "macos/Package.swift",
    "macos/Sources/AutoOKXCore/Client.swift",
    "src/autookx/control/server.py",
    "src/autookx/control/worker.py",
    "src/autookx/control/views.py",
    "src/autookx/research/suite.py",
    "src/autookx/cli.py",
    "DEVELOPMENT.md",
    "docs/组合研究.md",
    "docs/evidence/九组连续核对.csv",
    "docs/evidence/本轮日包覆盖.json",
    "docs/evidence/归档覆盖.csv",
]


def inspect_handoff():
    evidence = {}

    def read(path):
        raw = subprocess.check_output(
            ["git", "cat-file", "blob", HANDOFF + ":" + path], cwd=ROOT
        )
        evidence[path] = sha(raw)
        return raw.decode("utf-8-sig")

    text = {s: read(s) for s in FILES}
    project = tomllib.loads(text["pyproject.toml"])["project"]
    require(
        project["version"] == "0.3.0" and project["requires-python"] == ">=3.12",
        "project revision",
    )
    require(".macOS(.v14)" in text["macos/Package.swift"], "Mac deployment target")
    require(
        ".autookx" in text["macos/Sources/AutoOKXCore/Client.swift"],
        "legacy path changed",
    )
    bindings = {}
    for name in FILES:
        if name.endswith(".py"):
            unit = ast.parse(text[name])
            bindings[name] = [
                f.name
                for f in unit.body
                if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
            ]
            require(
                "ProvMO" not in text[name], "reader already present in pinned snapshot"
            )
    worker = ast.parse(text["src/autookx/control/worker.py"])
    run = next(
        n for n in worker.body if isinstance(n, ast.FunctionDef) and n.name == "run"
    )
    args = [a.arg for a in run.args.args]
    require(args == ["root", "params", "grid"], "unexpected worker input")
    groups = list(csv.DictReader(io.StringIO(text["docs/evidence/九组连续核对.csv"])))
    held = [r for r in groups if r["区间"] == "保留期"]
    require(
        len(groups) == 18
        and len(held) == 9
        and {r["组别"] for r in held} == {a + b for a in "ABC" for b in "123"},
        "group count",
    )
    values = {Decimal(r["净收益率"]) for r in held}
    require(
        len(values) == 1
        and all(r["成交笔数"] == "56" and r["期末余仓"] == "0" for r in held),
        "reported holdout",
    )
    coverage = json.loads(text["docs/evidence/本轮日包覆盖.json"])
    universe = list(csv.DictReader(io.StringIO(text["docs/evidence/归档覆盖.csv"])))
    require(
        sum(int(r["分钟数"]) for r in universe) == coverage["分钟线"]
        and len(universe) == coverage["有分钟记录的合约数"],
        "coverage cross-check",
    )
    require(PARTS["forward26"].stop <= coverage["起点"], "calendar overlap")
    return {
        "commit": HANDOFF,
        "files": evidence,
        "app_at_handoff": project["version"],
        "python": project["requires-python"],
        "macOS_min": 14,
        "worker_args": args,
        "ast_functions": bindings,
        "model_import_in_checked_entrypoints": False,
        "method": "static source and reported evidence cross-check, no mainline execution",
        "historical_days": {
            "from": utc(coverage["起点"]),
            "until": utc(coverage["终点"]),
            "contracts": len(universe),
            "minutes": coverage["分钟线"],
        },
        "reported_holdout": {
            "rows": len(held),
            "net_fraction": str(next(iter(values))),
            "from": utc(int(held[0]["起点"])),
            "until": utc(int(held[0]["终点"])),
            "fills_per_group": 56,
            "raw_inputs_independently_replayed": False,
        },
    }


if __name__ == "__main__":
    result = inspect_handoff()
    require(
        result == json.loads((ROOT / "evidence/mainline.json").read_bytes()),
        "handoff snapshot differs",
    )
    print("PASS", result["commit"], result["reported_holdout"])
