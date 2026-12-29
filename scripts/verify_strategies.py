"""离线联调策略中心。临时目录只替换 GitHub 读取，仍走原生客户端和 Python 单请求入口。"""

import argparse
import os
import shlex
import subprocess
import sys
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from autosali.strategies import source
from autosali.strategies.__main__ import main
from autosali.strategies.contract import BASELINE, INDEX, encode, verify_content
from autosali.strategies.portfolio import (
    EXIT_PRESETS,
    FIVE_PRESETS,
    INDEX_V2,
    INDEX_V3,
    INDEX_V4,
    PIN_V4,
    PRESETS,
    directory,
)
from autosali.updates.payload import decode, read, require, sha

ROOT = Path(__file__).resolve().parents[1]
MAC = ROOT / "macos"


def example():
    rules = [
        BASELINE,
        replace(BASELINE, id="balanced", longPercent=54, shortPercent=46, floorBps=5),
        replace(BASELINE, id="explore", longPercent=52, shortPercent=48, floorBps=0),
    ]
    index = {"schema": INDEX, "revision": 1, "entries": [r.entry() for r in rules]}
    return {
        "manifest.json": encode(index),
        **{f"{r.id}/{r.version}.json": encode(asdict(r)) for r in rules},
    }


def validate(folder):
    raw = read(folder / "manifest.json", source.MAX_INDEX)
    index = decode(raw)
    require(index["schema"] in (INDEX, INDEX_V4))
    rules = directory(index)
    require(encode(index) == raw)
    files = {"manifest.json"}
    for rule in rules.values():
        name = f"{rule.id}/{rule.version}.json"
        path = folder / name
        require(not path.parent.is_symlink() and path.stat().st_mode & 0o111 == 0)
        verify_content(read(path, source.MAX_PACK), rule)
        files.add(name)
    require(not folder.is_symlink() and not (folder / "manifest.json").stat().st_mode & 0o111)
    require(
        all(
            not p.is_symlink() and (p.is_dir() or str(p.relative_to(folder)) in files)
            for p in folder.rglob("*")
        )
    )
    print("已核对", len(rules), "个策略包")
    print((PIN_V4 if index["schema"] == INDEX_V4 else "AutoSali-Strategies-SHA256") + ":", sha(raw))


def fixture(folder):
    # 测试专用的模拟 GitHub，禁止改变正式更新入口的来源和认证要求。
    root = Path.cwd()
    require(root.name.startswith("strategy-check-") and (root / "StrategyCheck").is_file())
    require(Path(os.environ["AUTOSALI_HOME"]).resolve() == root / "isolated")
    if folder:
        # 由 verify 在隔离目录外先逐包校验，沙盒子进程只读目标文件。
        index = read(folder / "manifest.json", source.MAX_INDEX)
        manifest = decode(index)
        require(manifest["schema"] == INDEX_V4)
        files = {"manifest.json": index}
        for rule in directory(manifest).values():
            name = f"{rule.id}/{rule.version}.json"
            files[name] = read(folder / name, source.MAX_PACK)
        message = "\n".join(
            (
                f"AutoSali-Strategies{suffix}-SHA256: "
                + sha(read(folder.parent / version / "manifest.json", source.MAX_INDEX))
            )
            for suffix, version in (("", "v1"), ("-V2", "v2"), ("-V3", "v3"), ("-V4", "v4"))
        )
    else:
        files = example()
        entries = decode(files["manifest.json"])["entries"]
        message = "AutoSali-Strategies-SHA256: " + sha(files["manifest.json"])
        for rev, schema, plans in (
            (2, INDEX_V2, PRESETS),
            (3, INDEX_V3, FIVE_PRESETS),
            (4, INDEX_V4, EXIT_PRESETS),
        ):
            entries.extend(plan.entry() for plan in plans)
            raw = encode({"schema": schema, "revision": rev, "entries": entries})
            message += f"\nAutoSali-Strategies-V{rev}-SHA256: " + sha(raw)
            files["manifest.json"] = raw
            for rule in plans:
                files[f"{rule.id}/{rule.version}.json"] = encode(asdict(rule))
        directory(decode(raw))
    head = "1" * 40
    record = {
        "name": source.BRANCH,
        "commit": {
            "sha": head,
            "author": {"id": 306046961},
            "committer": {"id": 19864447},
            "commit": {
                "tree": {"sha": "2" * 40},
                "verification": {"verified": True, "reason": "valid"},
                "message": message,
            },
        },
    }
    urls = {
        source.HEAD: encode(record),
        **{source._base(head, exits=True) + "/" + k: v for k, v in files.items()},
        **{
            source._base(head, five=True) + "/" + k: v
            for k, v in files.items()
            if k.endswith("/3.0.0.json")
        },
    }
    with patch.object(source, "_get", lambda url, limit: urls[url]):
        sys.argv = [sys.argv[0]]
        return main()


def verify(window, folder):
    if folder:
        folder = folder.absolute()
        require(folder.name == "v4")
        validate(folder)
    subprocess.run(["swift", "build", "--target", "AutoSaliCore", "-j", "3"], cwd=MAC, check=True)
    build = Path(
        subprocess.check_output(["swift", "build", "--show-bin-path"], cwd=MAC, text=True).strip()
    )
    with TemporaryDirectory(prefix="strategy-check-") as temp:
        root = Path(temp)
        binary = root / "StrategyCheck"
        sources = [MAC / "Scripts/StrategyCheck.swift"]
        if window:
            sources += [
                MAC / "Sources/AutoSali/Elements.swift",
                MAC / "Sources/AutoSali/OperationsLog.swift",
                MAC / "Sources/AutoSali/StrategyLibraryView.swift",
            ]
        subprocess.run(
            [
                "swiftc",
                "-parse-as-library",
                *(["-DSTRATEGY_WINDOW"] if window else []),
                "-I",
                build / "Modules",
                *sources,
                *(build / "AutoSaliCore.build").glob("*.swift.o"),
                "-o",
                binary,
            ],
            check=True,
        )
        dummy = root / "src/autosali/strategies/__main__.py"
        dummy.parent.mkdir(parents=True)
        dummy.touch()
        wrapper = root / ".venv/bin/python"
        wrapper.parent.mkdir(parents=True)
        command = shlex.join(
            [
                sys.executable,
                "-IB",
                str(Path(__file__).resolve()),
                "--fixture",
                *(["--exits", str(folder)] if folder else []),
            ]
        )
        wrapper.write_text(
            '#!/bin/sh\n[ "$*" = "-I -B -m autosali.strategies" ] || exit 2\nexec ' + command + "\n"
        )
        wrapper.chmod(0o700)
        subprocess.run(
            [binary, root, ROOT, *(["v4"] if folder else [])],
            check=True,
            timeout=None if window else 60,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--exits", type=Path, help="用独立数据分支的 strategies/v4 离线联调分档止盈止损"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--window", action="store_true", help="仅 Mac，打开隔离策略组件")
    mode.add_argument("--fixture", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument(
        "--validate", type=Path, help="核对独立数据分支中的 strategies/v1 或 strategies/v4 目录"
    )
    mode.add_argument("--example", type=Path, help="在新目录生成初版合成测试目录")
    args = parser.parse_args()
    if args.fixture:
        raise SystemExit(fixture(args.exits))
    if args.validate:
        validate(args.validate)
    elif args.example:
        args.example.mkdir()
        for name, data in example().items():
            path = args.example / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data)
        validate(args.example)
    else:
        if args.window and sys.platform != "darwin":
            parser.error("原生窗口需要 macOS")
        verify(args.window, args.exits)
