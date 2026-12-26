"""本机模拟专户向导。仅通过终端隐藏输入与 macOS 登录钥匙串交换凭证。"""

import asyncio
import getpass
import json
import sys
import warnings

import httpx

from .okx.account import preflight
from .okx.reconcile import reconcile
from .okx.wire import DemoKeys, Reader, Rejected, check_environment
from .settings import LEGACY_DIR, data_home

SERVICE = "local.autosali.demo.readonly"
LEGACY_SERVICE = "local.autookx.demo.readonly"


def service():
    # 旧安装保留同一条目。绝不在两个账户之间静默回退。
    home = data_home()
    return (
        LEGACY_SERVICE
        if home.name == LEGACY_DIR or (home / "legacy-storage").is_file()
        else SERVICE
    )


SLOT = "demo-v1"


def keychain():
    if sys.platform != "darwin":
        raise Rejected("此入口仅支持 macOS 登录钥匙串")
    from keyring.backends.macOS import Keyring

    return Keyring()


def load(vault) -> DemoKeys:
    check_environment()
    value = vault.get_password(service(), SLOT)
    if not value:
        raise Rejected("尚未配置钥匙串，请先运行 api.command")
    try:
        parts = json.loads(value)
        if (
            not isinstance(parts, list)
            or len(parts) != 4
            or not all(isinstance(s, str) for s in parts)
        ):
            raise ValueError
        return DemoKeys(*parts)
    except (TypeError, ValueError):
        raise Rejected("钥匙串条目无法使用，请重新配置") from None


def verify(keys):
    check_environment()
    with httpx.Client(timeout=10) as client:
        reader = Reader(client, keys, read_only_key=True)
        proof = preflight(reader)
        if proof.trade_permission:
            raise Rejected("仅接受模拟盘只读密钥，请取消交易权限")
        report = asyncio.run(reconcile(reader))
    if proof.pending_review or report["待核实"] or not report["余额匹配"]:
        raise Rejected("专户有待核实持仓、委托、成交或余额差异，未保存。请先在 OKX 核对记录")
    print(
        f"专户身份、只读权限、余额和私有推送均已核对。逐仓可用合约 {len(proof.catalog.products)} 个。下单仍禁用。"
    )


def configure(vault):
    check_environment()
    print("AutoSali · OKX 全球站模拟 API")
    print("仅使用标准模拟子账户的只读 API。禁止输入实盘密钥。")
    choice = input("1 配置或替换    2 复核已保存账户    3 删除本机条目    回车退出  ").strip()
    if choice == "3":
        if input("仅删除本机钥匙串条目，不会撤销交易所密钥。输入 DELETE 确认  ") == "DELETE":
            vault.delete_password(service(), SLOT)
            print("本机条目已删除。若有运行中的专户后台，请停止并重新启动。")
        return
    if choice == "2":
        verify(load(vault))
        return
    if choice != "1":
        return
    print("在 OKX 模拟交易的个人中心创建只读 API，独立核对模拟子账户 UID。")
    print("四项输入均不回显。请勿上传密钥或截图。Ctrl+C 可随时取消。")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        parts = [
            getpass.getpass(name + "  ")
            for name in ("预期子账户 UID", "API Key", "Secret Key", "Passphrase")
        ]
    keys = DemoKeys(*parts)
    print("正在核对身份、权限、永续合约、挂单和私有推送…")
    verify(keys)
    if input("仅保存至当前 Mac 登录钥匙串，替换同名模拟条目。输入 SAVE 确认  ") == "SAVE":
        vault.set_password(service(), SLOT, json.dumps(parts))
        print("已保存。停止原后台后运行 account.command，即可显示只读资产。")
    else:
        print("检查结束，未保存。")


def main():
    try:
        if not sys.stdin.isatty():
            raise Rejected("请在本机交互终端运行向导")
        configure(keychain())
        return 0
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        print("输入已取消，未保存。")
    except Rejected as exc:
        print("未通过 ·", exc)
    except Exception:  # noqa: BLE001  终端凭证入口禁止透出第三方异常内容
        # 不展示第三方库异常、系统路径、请求头、响应正文及输入。
        print("操作未完成。请核对钥匙串授权、网络、系统时间和模拟 API 配置。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
