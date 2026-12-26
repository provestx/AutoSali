"""合约资格快照。保留每个被排除产品的原因，不按当前名单反推过去。"""

from dataclasses import dataclass, field, replace

from autosali.models import Instrument

from .wire import Rejected, check_symbol, number, objects, timestamp


@dataclass
class Catalog:
    products: dict[str, Instrument] = field(default_factory=dict)
    excluded: dict[str, str] = field(default_factory=dict)

    def exclude(self, symbol: str, reason: str) -> None:
        self.products.pop(symbol, None)
        self.excluded[symbol] = reason


def parse_instrument(row: dict, at_ms: int) -> Instrument:
    for key, expected, reason in (
        ("instType", "SWAP", "非永续"),
        ("instCategory", "1", "非加密资产"),
        ("settleCcy", "USDT", "非 USDT 结算"),
        ("ctType", "linear", "非线性合约"),
        ("state", "live", "非交易状态"),
        ("expTime", "", "存在到期或下架时间"),
    ):
        if row.get(key) != expected:
            raise Rejected(reason)
    symbol = check_symbol(row.get("instId"))
    if row.get("ctValCcy") != symbol.split("-")[0] or row.get("ctMult") != "1":
        raise Rejected("面值单位或乘数不支持")
    if row.get("ruleType") != "normal":
        raise Rejected("特殊交易规则")
    listed = timestamp(row.get("listTime"))
    if listed > at_ms:
        raise Rejected("尚未上市")
    values = [
        number(row.get(k), positive=True) for k in ("ctVal", "lotSz", "minSz", "tickSz", "lever")
    ]
    if values[2] % values[1] or values[-1] < 1:
        raise Rejected("最小张数与步长或杠杆不符")
    return Instrument(symbol, *values, listed)


def catalog(rows: list, at_ms: int) -> Catalog:
    result = Catalog()
    for row in objects(rows):
        symbol = row.get("instId")
        if not isinstance(symbol, str) or not symbol:
            raise Rejected("产品标识缺失")
        if symbol in result.products or symbol in result.excluded:
            raise Rejected("合约标识重复")
        try:
            instrument = parse_instrument(row, at_ms)
        except Rejected as exc:
            result.excluded.setdefault(symbol, str(exc))
            continue
        result.products[symbol] = instrument
    if not result.products:
        raise Rejected("合格产品列表为空")
    return result


def intersection(public: Catalog, account: Catalog, banned: set[str]) -> Catalog:
    result = Catalog(excluded=public.excluded.copy())
    for symbol in account.products.keys() - public.products.keys():
        result.excluded.setdefault(symbol, "公开清单不可用")
    for symbol, product in public.products.items():
        other = account.products.get(symbol)
        if symbol in banned:
            result.exclude(symbol, "下架或待复核公告")
        elif not other:
            result.exclude(symbol, "账户不可用：" + account.excluded.get(symbol, "未列出"))
        elif replace(other, max_leverage=product.max_leverage) != product:
            result.exclude(symbol, "公开与账户合约规格不一致")
        else:
            result.products[symbol] = replace(
                product, max_leverage=min(product.max_leverage, other.max_leverage)
            )
    return result
