"""AutoSali 独立模拟探索规则。权重包没有交易权限，用户必须另行确认此规则。"""

from decimal import Decimal

from .demo_three import COST, PIN
from .updates.payload import sha

OLD_RULE = "autosali.3m.explore.v1"
OLD_CONTRACT = sha(
    (OLD_RULE + "/" + PIN + "/OKX-demo/BTC/55-45/same-sign/min-ioc/taker-5bp/180s").encode()
)


V2_RULE = "autosali.3m.explore.v2"
V2_CONTRACT = sha(
    (
        V2_RULE + "/" + PIN + "/OKX-demo/USDT-SWAP/extrapolation/55-45/min-ioc/one/taker-5bp/180s"
    ).encode()
)


RULE = "autosali.3m.explore.v3"
CONTRACT = sha(
    (
        RULE
        + "/"
        + PIN
        + "/OKX-demo/USDT-SWAP/extrapolation/55-45/min-ioc/max3/gross25pct/isolated-net/taker-5bp/180s"
    ).encode()
)


def direction(p, r, *, comparison=False):
    floor = COST if comparison else 0
    if p >= Decimal(".55") and r > floor:
        return "long"
    if p <= Decimal(".45") and r < -floor:
        return "short"
    return "flat"
