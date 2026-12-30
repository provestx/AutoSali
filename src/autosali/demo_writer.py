"""本机同一系统用户的模拟专户互斥。独立于数据目录与数据库。"""

import fcntl
import os
import pwd
import re
import stat
from contextlib import contextmanager
from pathlib import Path

from .okx.wire import Rejected


def _directory():
    # 使用系统用户目录，切换 AUTOSALI_HOME 或 HOME 都不能取得第二份执行权。
    return Path(pwd.getpwuid(os.getuid()).pw_dir) / ".autosali-writers"


@contextmanager
def reserve(account):
    if not re.fullmatch("[0-9a-f]{64}", account):
        raise Rejected("专户身份无效")
    folder = _directory()
    folder.mkdir(exist_ok=True, mode=0o700)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Rejected("专户互斥目录需要本人所有且权限为 0700")
    # 关闭即释放，不删除文件，避免两个进程锁住不同 inode。
    fd = os.open(folder / account, os.O_NOFOLLOW | os.O_CLOEXEC | os.O_RDWR | os.O_CREAT, 0o600)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_nlink != 1
        ):
            raise Rejected("专户互斥文件异常")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Rejected("同一模拟专户已由本机其他后台守护，请返回原后台。") from None
        yield
    finally:
        os.close(fd)
