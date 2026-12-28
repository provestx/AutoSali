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
from autosali.strategies.contract import BASELINE, INDEX, catalog, encode, verify_pack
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
    rules = catalog(decode(raw))
    files = {"manifest.json"}
    for rule in rules.values():
        name = f"{rule.id}/{rule.version}.json"
        path = folder / name
        require(not path.parent.is_symlink() and path.stat().st_mode & 0o111 == 0)
        verify_pack(read(path, source.MAX_PACK), rule)
        files.add(name)
    require(not folder.is_symlink() and not (folder / "manifest.json").stat().st_mode & 0o111)
    require(
        all(
            not p.is_symlink() and (p.is_dir() or str(p.relative_to(folder)) in files)
            for p in folder.rglob("*")
        )
    )
    print("已核对", len(rules), "个策略包")
    print("AutoSali-Strategies-SHA256:", sha(raw))


def fixture():
    # 测试专用的模拟 GitHub，禁止改变正式更新入口的来源和认证要求。
    root = Path.cwd()
    require(root.name.startswith("strategy-check-") and (root / "StrategyCheck").is_file())
    require(Path(os.environ["AUTOSALI_HOME"]).resolve() == root / "isolated")
    files = example()
    digest = sha(files["manifest.json"])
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
                "message": f"AutoSali-Strategies-SHA256: {digest}",
            },
        },
    }
    urls = {
        source.HEAD: encode(record),
        **{source._base(head) + "/" + k: v for k, v in files.items()},
    }
    with patch.object(source, "_get", lambda url, limit: urls[url]):
        sys.argv = [sys.argv[0]]
        return main()


def verify(window):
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
        command = shlex.join([sys.executable, "-IB", str(Path(__file__).resolve()), "--fixture"])
        wrapper.write_text(
            '#!/bin/sh\n[ "$*" = "-I -B -m autosali.strategies" ] || exit 2\nexec ' + command + "\n"
        )
        wrapper.chmod(0o700)
        subprocess.run([binary, root, ROOT], check=True, timeout=None if window else 60)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--window", action="store_true", help="仅 Mac，打开隔离策略组件")
    mode.add_argument("--fixture", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument("--validate", type=Path, help="核对独立数据分支中的 strategies/v1 目录")
    mode.add_argument("--example", type=Path, help="在新目录生成初版合成测试目录")
    args = parser.parse_args()
    if args.fixture:
        raise SystemExit(fixture())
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
        verify(args.window)
