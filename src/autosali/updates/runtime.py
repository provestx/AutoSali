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

from .payload import read, require, sha

INSTALLED = Path(__file__).resolve().parents[3]
BUILD_PROTOCOL = 1
BUILD_TOOLS = (
    "scripts/bootstrap.sh",
    "macos/Scripts/build-mac.sh",
    "macos/Scripts/make-icon.swift",
)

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
    native = len(args) >= 2 and args[0] == "/bin/bash" and Path(args[1]).name == "build-mac.sh"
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


def _build_spec(root):
    """只比较参与安装的配置。测试和格式化配置不参与发行构建。"""
    spec = tomllib.loads(read(root / "pyproject.toml").decode())
    for name in ("version", "description", "dependencies", "optional-dependencies"):
        spec["project"].pop(name, None)
    tool = spec["tool"]
    for name in ("pytest", "ruff"):
        tool.pop(name, None)
    spec.pop("dependency-groups", None)  # 安装命令固定 --no-dev，锁文件仍逐包核对。
    protocol = tool.pop("autosali-build", {})
    accepted = protocol.get("prepare-with") if isinstance(protocol, dict) else None
    require(
        type(accepted) is list
        and all(type(n) is int and n > 0 for n in accepted)
        and BUILD_PROTOCOL in accepted,
        "新版需要其他构建工具，请使用核实过的完整安装包，已保留旧版",
    )
    return spec


def _verify_installed_tools(current, target, baseline):
    # 清单必须与确认时的基线一致。无可信清单时只可使用与签名版本相同的工具。
    listing = current / "SHA256SUMS"
    sums = None
    if baseline and listing.is_file():
        data = read(listing, 512 * 1024)
        require(sha(data) == baseline, "安装清单已变化，请重新检查版本")
        sums = set(data.splitlines())
    for name in BUILD_TOOLS:
        local = read(current / name)
        future = read(target / name)
        if sums is None:
            require(local == future, TOOL_CHANGE)
        else:
            require(f"{sha(local)}  {name}".encode() in sums, "本机构建工具已变化，请重新安装")


def verify_build_inputs(current, target, baseline=None):
    """维护期间只运行已安装的工具。SwiftPM 清单、构建后端和依赖来源仍须核对。"""
    _verify_installed_tools(current, target, baseline)
    manifest = "macos/Package.swift"
    require(read(current / manifest) == read(target / manifest), TOOL_CHANGE)
    require(_build_spec(current) == _build_spec(target), TOOL_CHANGE)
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


def prepare_release(target: Path, release: str, progress, baseline=None):
    if sys.platform != "darwin":
        return
    from autosali.desktop import native_app

    progress("正在核对本机构建工具与新版兼容性，原版仍可启动")
    verify_build_inputs(INSTALLED, target, baseline)
    helper = INSTALLED / "scripts/bootstrap.sh"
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
