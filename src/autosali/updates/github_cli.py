"""只在已知安装位置选择 GitHub CLI。登录秘密不能经由项目目录或调用方 PATH。"""

import os
import pwd
import stat
from pathlib import Path

SYSTEM = (Path("/opt/homebrew"), Path("/usr/local"), Path("/usr"))


def environment():
    """隔离令牌、配置覆盖和插件环境。调用工具时另将工作目录固定为根目录。"""
    return {
        "HOME": pwd.getpwuid(os.getuid()).pw_dir,
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "GH_PROMPT_DISABLED": "1",
        "GH_NO_UPDATE_NOTIFIER": "1",
    }


def _safe(path, kind):
    info = path.lstat()
    return (
        kind(info.st_mode)
        and info.st_uid in (0, os.getuid())
        and not info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
    )


def _package_link(prefix, target):
    """仅接受可识别的 gh 安装目录，不把同前缀下的项目文件当作 CLI。"""
    if prefix in SYSTEM:
        return target.is_relative_to(prefix / "Cellar/gh")
    parts = target.relative_to(prefix).parts
    if parts[0] in ("share", "lib", "libexec", "opt"):
        parts = parts[1:]
    return len(parts) >= 2 and (parts[0] == "gh" or parts[0].startswith(("gh_", "gh-")))


def _candidate(prefix):
    """允许安装前缀内的包管理器链接。实际执行校验后的绝对路径。"""
    folder = prefix / "bin"
    entry = folder / "gh"
    if not _safe(prefix, stat.S_ISDIR) or not _safe(folder, stat.S_ISDIR):
        return None
    target = entry.resolve(strict=True)
    if target.name != "gh" or not target.is_relative_to(prefix):
        return None
    if target != entry and not _package_link(prefix, target):
        return None
    for parent in target.parents:
        if parent == prefix:
            break
        if not _safe(parent, stat.S_ISDIR):
            return None
    if (
        _safe(target, stat.S_ISREG)
        and not target.lstat().st_mode & (stat.S_ISUID | stat.S_ISGID)
        and os.access(target, os.X_OK)
    ):
        return str(target)
    return None


def executable():
    """只接受系统指定的登录主目录，不从 PATH、工作目录或自定义 HOME 选择程序。"""
    try:
        home = Path.home()
        if not home.is_absolute() or home != Path(environment()["HOME"]):
            return None
        roots = SYSTEM
        if _safe(home, stat.S_ISDIR) and home.stat().st_uid == os.getuid():
            roots = (*roots, home / ".local")
        for prefix in roots:
            try:
                if path := _candidate(prefix):
                    return path
            except (OSError, RuntimeError):
                continue
    except (KeyError, OSError, RuntimeError):
        pass
    return None
