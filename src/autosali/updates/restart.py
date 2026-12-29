"""安装提交后单独请求切换。收到新窗口信号之前保留旧管理窗口。"""

import os
import subprocess
import sys
import tempfile
import time

from autosali import desktop, local
from autosali.settings import Rejected

from .payload import require, version

WAIT = "新版已安装。后台仍在退出或维护，请稍后点「继续切换」。"
RETRY = "新版尚未显示，已保留原窗口、安装目录和备份。可点「继续切换」。"


def ready(home):
    """观察真实的服务锁，不能仅凭套接字消失就启动第二个服务。"""
    try:
        with local.exclusive(home, "service.lock"):
            return not any(
                os.path.lexists(home / path) for path in ("control.sock", "pg16/postmaster.pid")
            )
    except local.Busy:
        return False


def stop_previous(home, progress, *, timeout=60):
    if ready(home):
        return
    progress("正在核对模拟会话和研究任务")
    deadline = time.monotonic() + timeout
    sent = False
    while True:
        if ready(home):
            return
        if not sent:
            try:
                status = desktop.service_request(home, {"op": "updateStatus"})
            except (OSError, ValueError):
                status = None
            if status and status.get("stopping") is False:
                require(
                    status.get("version") == local.VERSION,
                    "后台版本已变化，已保留当前连接。请在对应窗口检查更新。",
                )
                try:
                    answer = desktop.service_request(
                        home, {"op": "stopForUpdate", "confirmed": True, "version": local.VERSION}
                    )
                except (OSError, ValueError):
                    raise Rejected("原后台未确认切换，请核对原窗口的运行状态。") from None
                require(
                    answer.get("blocked") != "research",
                    "研究仍在运行。完成后点「继续切换」，无需重新下载。",
                )
                require(
                    answer.get("blocked") != "session",
                    "模拟会话尚未收尾。请先核清持仓和委托，结束后点「继续切换」。",
                )
                require(answer.get("stopping") is True, WAIT)
                sent = True
                progress("正在等待旧服务和数据库安全退出")
        if time.monotonic() >= deadline:
            raise Rejected(WAIT)
        time.sleep(0.25)


def open_window(target, progress, *, timeout=480):
    env = {k: os.environ[k] for k in ("HOME", "USER", "LOGNAME", "TMPDIR") if k in os.environ}
    env.update(PATH="/usr/bin:/bin:/usr/sbin:/sbin", LANG="en_US.UTF-8", AUTOSALI_ENV="demo")
    phases = ("核对数据库和备份", "等待本机管理服务就绪", "打开管理窗口", "管理窗口已显示")
    seen = set()
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(
            ["/bin/bash", "scripts/mac.sh", "desktop"],
            cwd=target,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        deadline = time.monotonic() + timeout
        while process.poll() is None and time.monotonic() < deadline:
            # 只识别由本轮管理窗口回执产生的固定行，绝不转发构建输出。
            fd = output.fileno()
            lines = os.pread(fd, 8192, max(0, os.fstat(fd).st_size - 8192)).split(b"\n")[:-1]
            for phase in phases:
                if phase not in seen and ("启动阶段：" + phase).encode() in lines:
                    seen.add(phase)
                    progress(phase)
                    if phase == phases[-1] and process.poll() is None:
                        return
            time.sleep(0.25)
    raise Rejected(RETRY)


def activate(manager, target):
    item = manager.state.get("installed")
    require(
        sys.platform == "darwin"
        and item
        and item.get("managed") is True
        and target == item["version"]
        and version(target) > version(local.VERSION),
        "待切换版本已变化，请刷新更新中心",
    )
    manager.progress("正在复核新版文件和启动位置")
    dest = desktop.verified_target(item)
    stop_previous(manager.home, manager.progress)
    require(desktop.verified_target(item) == dest, "启动目录发生变化，已停止切换")
    manager.progress("正在启动 AutoSali " + target)
    open_window(dest, manager.progress)
    return "已切换至 AutoSali " + target
