"""在启动版本登记前准备独立运行环境。只从已安装版本调用固定构建入口。"""

import os
import re
import signal
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

from autosali.settings import Rejected

from .payload import read, require

TOOL_CHANGE = "构建入口或依赖来源改变，请使用核实过的完整安装包，已保留旧版"
ERRORS = {
    13: "组件校验失败，请核对本机缓存和软件来源",
    14: "工具下载中断，请检查网络后重试",
    15: "未能同步锁定依赖，请检查网络、磁盘空间和 Python 3.12 环境",
}
STAGES = {
    "核对本机组件缓存": "正在核对本机组件缓存",
    "下载工具": "未找到匹配的本机工具，正在限时下载",
    "离线同步": "正在用本机缓存同步新版锁定依赖",
    "联网补齐": "缓存不全，正在联网补齐新版依赖",
}


def run_step(args, cwd, timeout, failure, *, progress=None):
    """仅回收本次独立构建进程组。输出仅转发已知阶段，屏蔽工具原始诊断。"""
    env = {k: os.environ[k] for k in ("HOME", "USER", "LOGNAME", "TMPDIR") if k in os.environ}
    env.update(PATH="/usr/bin:/bin:/usr/sbin:/sbin", LANG="en_US.UTF-8", AUTOSALI_ENV="demo")
    # 仅识别本机固定构建脚本的已知诊断，不转发或持久化原始输出。
    native = args == ["/bin/bash", "Scripts/build-mac.sh"]
    with subprocess.Popen(
        args,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if progress or native else subprocess.DEVNULL,
        stderr=subprocess.STDOUT if native else subprocess.DEVNULL,
        start_new_session=True,
    ) as child:
        end = time.monotonic() + timeout
        sent = set()
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.wait()
                raise Rejected(failure + "（准备超时）")
            try:
                output, _ = child.communicate(timeout=min(remaining, 1) if progress else remaining)
                break
            except subprocess.TimeoutExpired as exc:
                if progress:
                    for stage, text in STAGES.items():
                        if stage not in sent and ("启动阶段：" + stage).encode() in (
                            exc.output or b""
                        ):
                            progress(text)
                            sent.add(stage)
        if child.returncode:
            if native and b"SwiftUIMacros.StateMacro" in output and b"plugin" in output:
                raise Rejected("当前 Apple 命令行开发工具缺少 SwiftUI 状态宏插件，请检查兼容更新。")
            raise Rejected(ERRORS.get(child.returncode, failure) if progress else failure)


def verify_build_inputs(current, target):
    """不能在维护进程中运行新下载的构建脚本、插件、钩子或任意源依赖。"""
    for name in (
        "macos/Package.swift",
        "macos/Scripts/build-mac.sh",
        "macos/Scripts/make-icon.swift",
    ):
        require(read(current / name) == read(target / name), TOOL_CHANGE)
    old = tomllib.loads(read(current / "pyproject.toml").decode())
    new = tomllib.loads(read(target / "pyproject.toml").decode())
    for spec in (old, new):
        # 允许版本和锁定依赖演进，不能在维护时引入任意构建后端。
        for name in ("version", "description", "dependencies", "optional-dependencies"):
            spec["project"].pop(name, None)
    require(old == new, TOOL_CHANGE)
    require(not list((target / "macos").glob("Package@*.swift")), TOOL_CHANGE)
    require(not any((target / name).exists() for name in ("hatch.toml", "uv.toml")), TOOL_CHANGE)
    lock = tomllib.loads(read(target / "uv.lock").decode())
    for pkg in lock["package"]:
        if pkg["name"] == "autosali":
            require(pkg["source"] == {"editable": "."}, TOOL_CHANGE)
            continue
        require(pkg["source"] == {"registry": "https://pypi.org/simple"}, TOOL_CHANGE)
        assets = [*pkg.get("wheels", [])]
        if "sdist" in pkg:
            assets.append(pkg["sdist"])
        for wheel in assets:
            url = urlsplit(wheel["url"])
            require(
                url.scheme == "https"
                and url.netloc == "files.pythonhosted.org"
                and re.fullmatch("sha256:[a-f0-9]{64}", wheel["hash"]),
                TOOL_CHANGE,
            )


def prepare_release(target: Path, release: str, progress):
    if sys.platform != "darwin":
        return
    from autosali.desktop import native_app

    current = Path(__file__).resolve().parents[3]
    progress("正在核对本机构建入口和新版运行条件，原版仍可启动")
    verify_build_inputs(current, target)
    helper = current / "scripts/bootstrap.sh"
    require(read(helper) == read(target / "scripts/bootstrap.sh"), TOOL_CHANGE)
    run_step(
        ["/usr/bin/xcrun", "--find", "swift"],
        target,
        15,
        "未找到可用的 Apple 命令行开发工具",
    )
    run_step(
        ["/bin/bash", helper, "prepare"],
        target,
        1080,
        "新版组件准备失败，未切换启动版本",
        progress=progress,
    )
    progress("正在构建新版 Mac 界面并核验签名，可能需要几分钟")
    native_app(target / "macos", cache=True, release=release)
