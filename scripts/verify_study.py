"""从逐笔回放重新核算十八条连续账本，并导出可审计的中文矩阵。"""

import csv
import gzip
import json
from collections import Counter
from decimal import Decimal as D
from hashlib import sha256
from pathlib import Path

from autosali.market import HOUR
from autosali.okx.reviews import quarantined
from autosali.research.limits import GROUPS
from autosali.settings import setting


def require(test, reason):
    if not test:
        raise ValueError(reason)


def read(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def settlements(root, start, end, names):
    """若提供日包缓存，按结算前净仓与当分钟开盘价重算资金费。"""
    import polars as pl

    from autosali.market import DAY

    events = []
    for t in range(start, end, DAY):
        rates = pl.read_parquet(root / f"{t}.rates.parquet").filter(pl.col("symbol").is_in(names))
        if rates.is_empty():
            continue
        opened = pl.read_parquet(root / f"{t}.1m.parquet", columns=["symbol", "ms", "open"])
        joined = rates.join(opened, on=["symbol", "ms"], how="left", validate="1:1")
        events.extend(joined.select("ms", "symbol", "funding_rate", "open").iter_rows())
    return sorted(events)


def verify_funding(case, products, events):
    ordered = iter(case["委托与成交"])
    order = next(ordered, None)
    quantities = {}
    amount = D(0)
    for stamp, name, rate, price in events:
        while order and order["时间"] < stamp:
            quantities[order["合约"]] = D(order["余仓"])
            order = next(ordered, None)
        if quantities.get(name):
            require(rate is not None and price is not None, "持仓结算缺少费率或价格")
            amount += quantities[name] * D(products[name]["contract_value"]) * price * rate
    require(abs(amount - D(case["摘要"]["资金费净支出"])) < D("1e-14"), "资金费不一致")


def verify_case(case, products, signals):
    result = case["摘要"]
    positions = {}
    stamps = set()
    clients = set()
    fees = net = volume = D(0)
    average = {}
    for o in case["委托与成交"]:
        name = o["合约"]
        price = D(o["价格"])
        qty = D(o["成交"])
        fee = D(o["手续费"])
        require(o["编号"] not in clients, "重复意图")
        clients.add(o["编号"])
        require(result["起点"] <= o["时间"] < result["终点"], "委托时间越界")
        require(
            0 <= qty <= D(o["委托"]) and (not qty or price > 0) and fee >= 0, "成交数量或费用异常"
        )
        require(o["方向"] in ("LONG", "SHORT"), "未知方向")
        direction = 1 if o["方向"] == "LONG" else -1
        if o["限价"] and qty:
            require(direction * (price - D(o["限价"])) <= 0, "成交越过 IOC 限价")
        face = D(products[name]["contract_value"])
        require(qty % D(products[name]["lot"]) == 0, "成交偏离张数步长")
        notional = qty * price * face
        volume += notional
        require(fee == notional * D(case["配置"]["fee"]), "逐笔手续费不符")
        prior = positions.get(name, D(0))
        after = prior + qty * direction
        realized = D(0)
        if o["只减仓"]:
            if qty:
                realized = -direction * (price - average[name]) * qty * face
            require(after * prior >= 0 and abs(after) <= abs(prior), "只减仓反转或扩大敞口")
        else:
            key = (name, o["时间"] // HOUR)
            require(key not in stamps and o["限价"], "同小时重复新增或非 IOC")
            require(name not in quarantined(o["时间"]), "公告生效后新增风险")
            stamps.add(key)
            if not prior:
                require(signals.get((name, key[1] * HOUR)) == direction, "开仓不在原始突破候选内")
            if qty:
                require(prior * direction >= 0, "新增成交反向")
                average[name] = (average.get(name, D(0)) * abs(prior) + price * qty) / abs(after)
        require(abs(realized - D(o["已实现"])) < D("1e-16"), "已实现盈亏不符")
        positions[name] = after
        require(
            after == D(o["余仓"]) and sum(q != 0 for q in positions.values()) <= 5, "余仓或名额不符"
        )
        fees += fee
        net += realized - fee
    require(volume == D(result["换手名义"]), "换手不符")
    require(fees == D(result["手续费"]), "手续费不符")
    require(not any(positions.values()) and not result["期末余仓"], "存在期末仓位，须另行核对估值")
    net -= D(result["资金费净支出"])
    require(abs(net - 10000 * D(result["净收益率"])) <= D("0.000000001"), "现金账本不匹配")
    require(
        D(result["正常预算峰值"]) <= D(".025") and D(result["兜底预算峰值"]) <= D(".05"), "预算超额"
    )
    require(not result["数据不足"], "连续试验存在数据异常")


def verify(folder: Path, destination: Path):
    destination.mkdir(parents=True, exist_ok=True)
    data = []
    checks = {}
    for title in ("前段", "保留期"):
        summary = json.loads((folder / (title + ".json")).read_text())
        raw = folder / title / "评分及原始候选.json.gz"
        require(
            sha256(gzip.decompress(raw.read_bytes())).hexdigest() == summary["原始打分摘要"],
            "打分摘要变化",
        )
        products = json.loads((folder / title / "观察精度.json").read_text())
        signals = {(r["symbol"], r["at_ms"]): r["候选"] for r in read(raw)}
        lists = 0
        for file in sorted((folder / title).rglob("币池.json.gz")):
            for stamp, members in read(file).items():
                require(len(members) == len(set(members)) <= 30, "名单错误")
                require(not quarantined(int(stamp)).intersection(members), "已确认下架仍在池内")
                lists += 1
        rows = summary["九组连续"]
        require(tuple(row["组别"] for row in rows) == GROUPS, "九组不完整")
        count = 0
        cache = Path(setting("AUTOSALI_ARCHIVE", "data/history")) / "parquet"
        events = None
        if (cache / "summary.json").exists():
            symbols = sorted({s for s, _ in signals})
            events = settlements(cache, summary["起点"], summary["终点"], symbols)
        for row in rows:
            case = read(folder / title / "连续" / (row["组别"] + ".json.gz"))
            require(case["摘要"] == row, "报告与账本不符")
            verify_case(case, products, signals)
            if events is not None:
                verify_funding(case, products, events)
            count += len(case["委托与成交"])
            data.append(
                {
                    "区间": title,
                    **{k: v for k, v in row.items() if k not in ("数据不足", "计划拒绝", "最差日")},
                    "最差日开始": row["最差日"][0],
                    "最差日净收益率": row["最差日"][1],
                }
            )
        checks[title] = {
            "名单快照核对": lists,
            "逐笔意图核对": count,
            "合格账本": len(rows),
            "资金费从日包重算": events is not None,
            "原始打分摘要": summary["原始打分摘要"],
        }
    with (destination / "九组连续核对.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(data[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(data)
    train = json.loads((folder / "前段.json").read_text())
    checks["前段独立日型"] = (
        dict(Counter(r["事后日型"] for r in train["独立日"]["B2"])) if "独立日" in train else {}
    )
    (destination / "回放核对.json").write_text(
        json.dumps(checks, ensure_ascii=False, indent=2) + "\n"
    )
    return checks


if __name__ == "__main__":
    print(
        json.dumps(
            verify(
                Path(setting("AUTOSALI_REPORTS", "reports/study")),
                Path(setting("AUTOSALI_AUDIT", "reports/audit")),
            ),
            ensure_ascii=False,
        )
    )
