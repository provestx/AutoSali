"""仅供本机后台调用的模拟交易钥匙串。与旧版只读专户、GitHub 和研究凭证隔离。"""

import json
from contextlib import contextmanager
from threading import RLock

from .okx.demo import DemoAPI, DemoError, DemoKeys, resolve_main
from .okx.wire import DemoLookup, Rejected, check_environment
from .vault import keychain

SERVICE = "local.autosali.demo.trading"
SLOT = "demo-v1"
_LOCK = RLock()


@contextmanager
def _store():
    try:
        check_environment()
    except Rejected:
        raise DemoError("environment", "仅允许欧易模拟环境使用模拟交易钥匙串") from None
    with _LOCK:
        try:
            yield keychain()
        except DemoError:
            raise
        except Exception:  # noqa: BLE001  第三方钥匙串异常可能携带输入、身份或系统路径。
            raise DemoError("keychain", "请检查本机 Mac 登录钥匙串及访问授权") from None


def _decode(value: str) -> DemoKeys:
    try:
        parts = json.loads(value)
        if not isinstance(parts, list) or len(parts) != 4:
            raise ValueError
        return DemoKeys(*parts)
    except (ValueError, TypeError, RecursionError):
        raise DemoError("keychain", "模拟交易条目损坏，请重新配置") from None


def configured() -> bool:
    """仅报告条目是否存在，不代表已验证或已取得执行权。"""
    with _store() as vault:
        return vault.get_password(SERVICE, SLOT) is not None


def load() -> DemoKeys:
    with _store() as vault:
        value = vault.get_password(SERVICE, SLOT)
        if value is None:
            raise DemoError("missing", "请先在模拟盘设置中配置模拟专户")
        return _decode(value)


def verify() -> dict:
    """只读复核已保存凭证，不激活交易。"""
    with _LOCK, DemoAPI(load()) as api:
        return api.verify()


def save(keys: DemoKeys | DemoLookup) -> dict:
    """只读校验完成后才替换本机条目。返回验证摘要，严禁向前端回填密钥。"""
    with _store() as vault:
        if isinstance(keys, DemoLookup):
            keys = resolve_main(keys)
        with DemoAPI(keys) as api:
            result = api.verify()
        value = json.dumps([keys.uid, keys.key, keys.secret, keys.passphrase])
        check_environment()
        vault.set_password(SERVICE, SLOT, value)
        if vault.get_password(SERVICE, SLOT) != value:
            raise DemoError("keychain", "模拟交易条目写入后无法核实")
        return result


def delete() -> None:
    """只移除本机模拟交易条目。运行层先停用并释放持有凭证的会话。"""
    with _store() as vault:
        if vault.get_password(SERVICE, SLOT) is not None:
            vault.delete_password(SERVICE, SLOT)
            if vault.get_password(SERVICE, SLOT) is not None:
                raise DemoError("keychain", "模拟交易条目删除后仍可读取")
