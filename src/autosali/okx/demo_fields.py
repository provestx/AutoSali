"""只允许研究和会话核验需要的模拟盘字段离开适配器。未知值不补零。"""

from .account import AccountCheck
from .contracts import identifier
from .wire import Rejected, check_symbol, number, timestamp

ACK = "ordId clOrdId sCode ts"
BALANCE = "uTime"
CURRENCY = "ccy eq availBal uTime upl liab isoLiab crossLiab"
POSITION = (
    "instType instId mgnMode posSide pos avgPx markPx upl realizedPnl pnl fee fundingFee "
    "liqPx lever margin ccy cTime uTime"
)
ORDER = (
    "instType instId ordId clOrdId tdMode posSide side ordType reduceOnly state px sz "
    "accFillSz avgPx fee feeCcy pnl cTime uTime"
)
STOP = (
    "instType instId algoId algoClOrdId tdMode posSide side ordType reduceOnly state "
    "slTriggerPxType slTriggerPx slOrdPx sz closeFraction tpTriggerPx cTime uTime"
)
FILL = (
    "instType instId ordId clOrdId tradeId posSide side fillSz fillPx fillTime fee feeCcy "
    "fillPnl fillMarkPx fillIdxPx ts"
)
FUNDING = "instType instId mgnMode subType ccy pnl ts sz px"

_VALUES = {
    "instType": {"SWAP"},
    "posSide": {"net"},
    "mgnMode": {"isolated"},
    "tdMode": {"isolated"},
    "ccy": {"USDT"},
    "feeCcy": {"USDT"},
    "reduceOnly": {"true", "false"},
    "side": {"buy", "sell"},
    "state": {"live", "partially_filled", "canceled", "mmp_canceled", "filled", "pause"},
    "ordType": {
        "ioc",
        "market",
        "conditional",
        "oco",
        "chase",
        "trigger",
        "move_order_stop",
        "iceberg",
        "twap",
        "smart_iceberg",
        "limit",
        "post_only",
        "fok",
        "optimal_limit_ioc",
    },
    "slTriggerPxType": {"mark", "last", "index"},
    "sCode": {"0"},
    "subType": {"173", "174"},
}


def select(row: dict, fields: str) -> dict:
    """拒绝未核实的标量类型。账户身份、仓位 ID、标签、备注和嵌套原文不在清单内。"""
    result = {}
    for key in fields.split():
        value = row.get(key)
        if value in ("", None):
            continue
        try:
            if not isinstance(value, str):
                raise Rejected("模拟盘字段类型异常")
            if key in _VALUES:
                if value not in _VALUES[key]:
                    raise Rejected("模拟盘回报超出支持范围")
            elif key == "instId":
                check_symbol(value)
            elif key in ("ordId", "clOrdId", "tradeId", "algoId", "algoClOrdId"):
                identifier(value)
            elif key in ("cTime", "uTime", "fillTime", "ts"):
                if 1_000_000_000 <= timestamp(value) < 10_000_000_000:
                    raise Rejected("模拟盘时间疑似 Unix 秒，须使用 UTC 毫秒")
            else:
                number(value, signed=True)
        except Rejected:
            if fields == STOP:
                # 静态字段名来自本机白名单，不记录值或外部异常文本。
                raise AccountCheck("algo_" + key.lower()) from None
            raise
        result[key] = value
    return result
