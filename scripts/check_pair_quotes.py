"""用合成盘口对照两个宿主版本，运行方法见 docs/报价核验.md。"""

import inspect
from contextlib import contextmanager

from test_pair_quotes import NAMES, Endpoint, T, host, ticker


def snapshot(case, early):
    rows = [ticker(k) for k in NAMES[:43]]
    for row in rows[:14]:
        if case == "持续过期" or (early and case == "由过期转新鲜"):
            row["ts"] = str(T - 5000)
        if case == "缺24小时成交量":
            row["volCcy24h"] = ""
        if case == "价差过宽":
            row["bidPx"] = "99.00"
    return rows


def check(case, expected_old, expected_new):
    with contextmanager(host.__wrapped__)() as (api, _, _, batches, calls):
        current = snapshot(case, False)
        if "names" in inspect.signature(api.pair_quotes).parameters:
            batches.append(current)
            out = api.pair_quotes(set(NAMES[:43]), set(), T + 5000, {})
            expected = expected_new, 1
        else:
            batches.extend([snapshot(case, True), current])
            api.three_market()
            out = api.pair_quotes()
            expected = expected_old, 2
        actual = len(out), calls[Endpoint.TICKERS]
        print(case, "有效报价", len(out), "读取次数", actual[1])
        assert actual == expected and not batches


if __name__ == "__main__":
    check("全有效", 43, 43)
    check("由过期转新鲜", 29, 43)
    check("持续过期", 29, 29)
    check("缺24小时成交量", 29, 43)
    check("价差过宽", 29, 29)
