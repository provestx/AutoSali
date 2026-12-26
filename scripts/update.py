"""从固定的私有开发分支并排安装新版。兼容命令行工具随附的 Python 3.9。"""

import os
import plistlib
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

REMOTE = "https://github.com/provestx/autookx.git"
BRANCH = "dev/mac-backend"


def read_version(root):
    for name in ("start.command", "uv.lock", "pyproject.toml", "macos/Scripts/Info.plist"):
        path = root / name
        if path.is_symlink() or not path.is_file():
            raise ValueError
    project = (root / "pyproject.toml").read_text(encoding="utf-8")
    matches = re.findall(r'^version = "([0-9]+\.[0-9]+\.[0-9]+)"$', project, re.MULTILINE)
    app = plistlib.loads((root / "macos/Scripts/Info.plist").read_bytes())
    if matches != [app["CFBundleShortVersionString"]]:
        raise ValueError
    return tuple(map(int, matches[0].split(".")))


def update(root):
    current = read_version(root)
    with tempfile.TemporaryDirectory(prefix=".AutoSali-", dir=root.parent) as temp:
        fresh = Path(temp) / "source"
        subprocess.run(
            [
                "git",
                "clone",
                "--single-branch",
                "--depth=1",
                "--branch",
                BRANCH,
                "--",
                REMOTE,
                str(fresh),
            ],
            check=True,
            env={
                key: val
                for key, val in os.environ.items()
                if not key.startswith(("AUTOSALI_", "AUTOOKX_"))
            },
        )
        incoming = read_version(fresh)
        if incoming <= current:
            print("分支上没有更高版本，已保留当前文件。")
            return None
        target = root.parent / ("AutoSali-" + ".".join(map(str, incoming)))
        if os.path.lexists(target):
            raise FileExistsError
        revision = subprocess.check_output(
            ["git", "-C", str(fresh), "rev-parse", "HEAD"], text=True
        )
        fresh.rename(target)
        print("已下载至独立目录", target)
        print("请核对发布说明和完整提交号", revision.strip())
        print("退出旧窗口，并在原终端按 Ctrl+C 停止后台。确认后运行")
        print("/bin/bash " + shlex.quote(str(target / "start.command")))
        return target


if __name__ == "__main__":
    try:
        os.umask(0o077)
        update(Path(__file__).resolve().parents[1])
    except FileExistsError:
        sys.exit("目标目录已存在，未覆盖。请检查同名版本。")
    except subprocess.CalledProcessError:
        sys.exit("请核实网络及 GitHub 私有仓库的 Git 读取权限。也可使用新版 ZIP。")
    except (ValueError, KeyError, OSError, plistlib.InvalidFileException):
        sys.exit("版本核对或写入失败，未替换原目录。")
