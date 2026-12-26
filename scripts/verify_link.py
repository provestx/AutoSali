"""用一次性 PostgreSQL 后台验收真实 Swift 客户端，不使用账户和历史库，联网核对须显式指定。"""

import argparse
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from autosali.local import cluster, connected, services

ROOT = Path(__file__).resolve().parents[1]
MAC = ROOT / "macos"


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
        if connected(home) or (home / "pg16/postmaster.pid").exists():
            raise RuntimeError("测试后台未完全停止")
        print("已核对断开连接和临时服务退出")


if __name__ == "__main__":
    main()
