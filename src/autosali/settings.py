"""AutoSali 设置。旧版仅作兼容输入，凭证不拼接、不复制、不打印。"""

import os
from pathlib import Path

PREFIX = "AUTOSALI_"
LEGACY = "AUTOOKX_"
LEGACY_DIR = ".autookx"


class Rejected(ValueError):
    """只包含本地生成的诊断文字，不带原始响应、账户标识或请求头。"""


def setting(key: str, default=None):
    suffix = key.removeprefix(PREFIX)
    current, previous = os.environ.get(PREFIX + suffix), os.environ.get(LEGACY + suffix)
    if previous is not None and current is not None and current != previous:
        raise Rejected("新旧配置冲突，请核对 " + PREFIX + suffix)
    return current if current is not None else previous if previous is not None else default


def group(name, parts):
    versions = [
        {k: os.environ[p + name + k] for k in parts if p + name + k in os.environ}
        for p in (PREFIX, LEGACY)
    ]
    if all(versions) and versions[0] != versions[1]:
        raise Rejected("凭证组不能混用两套环境变量")
    return versions[0] or versions[1]


def data_home():
    override = setting("HOME")
    if override is not None:
        if not Path(override).is_absolute():
            raise Rejected("数据目录须使用绝对路径")
        return Path(override)
    current, previous = Path.home() / ".autosali", Path.home() / LEGACY_DIR
    if os.path.lexists(previous):
        if os.path.lexists(current):
            raise Rejected("同时存在新旧数据目录，请先核对，未自动合并或切换")
        return previous
    return current


def required(key: str):
    value = setting(key)
    if not value:
        raise Rejected("缺少必要的本机配置 " + PREFIX + key)
    return value
