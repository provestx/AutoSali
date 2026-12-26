"""已人工核对正文的历史公告夹具，按首次发布时间生效。只代表列出的合约。"""

from dataclasses import dataclass

from .wire import Rejected, check_symbol


@dataclass(frozen=True, slots=True)
class Notice:
    symbol: str
    published: int
    deadline: int
    source: str

    def __post_init__(self):
        check_symbol(self.symbol)
        if not 0 < self.published <= self.deadline or not self.source.startswith(
            "https://www.okx.com/help/"
        ):
            raise Rejected("公告来源或时间无效")


DELISTINGS = (
    Notice(
        "RVN-USDT-SWAP",
        1794893423050,
        1795075200000,
        "https://www.okx.com/help/okx-to-delist-perpetual-futures-for-rvnusdt",
    ),
    Notice(
        "SOPH-USDT-SWAP",
        1796107903074,
        1796371200000,
        "https://www.okx.com/help/okx-to-delist-perpetual-futures-for-sophusdt-and-x-perp-for-sophusd",
    ),
    Notice(
        "PNUT-USDT-SWAP",
        1796888788979,
        1797235200000,
        "https://www.okx.com/help/okx-to-delist-perpetual-futures-for-pnutusdt",
    ),
)


def banned_at(at: int) -> frozenset[str]:
    return frozenset(n.symbol for n in DELISTINGS if n.published <= at)
