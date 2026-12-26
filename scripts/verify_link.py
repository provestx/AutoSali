"""用一次性 PostgreSQL 后台验收真实 Swift 客户端，完全不使用账户、历史库或网络。"""

import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from autosali.local import cluster, connected, services

ROOT = Path(__file__).resolve().parents[1]
MAC = ROOT / "macos"


def main():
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
            subprocess.run([binary, home], check=True, timeout=40)
        if connected(home) or (home / "pg16/postmaster.pid").exists():
            raise RuntimeError("测试后台未完全停止")
        print("已核对断开连接和临时服务退出")


if __name__ == "__main__":
    main()
