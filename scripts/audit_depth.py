"""核对官方 PNUT 逐笔和盘口样本。只下载固定公开文件，不解包到文件系统。"""

import csv
import io
import json
import tarfile
import time
import zipfile
from collections import Counter
from decimal import Decimal as D
from hashlib import sha256
from pathlib import Path

import httpx
import msgspec

from autosali.market import DAY, HOUR
from autosali.models import Side
from autosali.okx.depth import Depth
from autosali.okx.wire import Endpoint, Reader, Rejected, number, single
from autosali.settings import setting

SYMBOL = "PNUT-USDT-SWAP"
START = 1795564800000
SAMPLES = {
    "1": "https://static.okx.com/cdn/okex/traderecords/trades/daily/20261125/PNUT-USDT-SWAP-trades-2026-11-25.zip?v=1000",
    "4": "https://static.okx.com/cdn/okx/match/orderbook/pro/L2/400lv/daily/20261125/PNUT-USDT-SWAP-L2orderbook-400lv-2026-11-25.tar.gz",
}


def source(folder: Path, m: str):
    url = SAMPLES[m]
    path = folder / url.split("/")[-1].split("?")[0]
    if not path.exists():
        with httpx.Client(timeout=90) as client:
            rows = Reader(client).get(
                Endpoint.ARCHIVE,
                module=m,
                instType="SWAP",
                instFamilyList="PNUT-USDT",
                dateAggrType="daily",
                begin=str(START),
                end=str(START),
            )
            item = single(single(single(rows)["details"])["groupDetails"])
            if item["url"] != url:
                raise Rejected("目录地址变化，须先复核")
            download = client.get(url, follow_redirects=False)
            download.raise_for_status()
            path.write_bytes(download.content)
            time.sleep(0.5)
    return path


def pct(series, q):
    return str(sorted(series)[(len(series) * q - 1) // 1000])


def evaluate(folder: Path):
    folder.mkdir(exist_ok=True, parents=True)
    trades = source(folder, "1")
    archive = source(folder, "4")
    ids = set()
    by_minute = {}
    overlap = 0
    with zipfile.ZipFile(trades) as z, z.open(z.namelist()[0]) as stream:
        for r in csv.DictReader(io.TextIOWrapper(stream)):
            ts = int(r["created_time"])
            if (
                r["instrument_name"] != SYMBOL
                or r["trade_id"] in ids
                or not START - 8 * HOUR <= ts < START + 16 * HOUR
            ):
                raise Rejected("逐笔时间、标识或交易产品不符")
            overlap += int(ts >= START)
            ids.add(r["trade_id"])
            minute = ts // 60000 * 60000
            by_minute[minute] = by_minute.get(minute, D(0)) + number(r["size"])
    book = Depth(SYMBOL)
    quotes = {}
    spreads = []
    fills = Counter()
    total = Counter()
    scenarios = Counter()
    impact = []
    counts = Counter()
    previous = -1
    with tarfile.open(archive, "r|gz") as tf:
        member = tf.next()
        if not member.isfile() or member.size > 256 * 1024**2:
            raise Rejected("盘口归档结构无效")
        for line in tf.extractfile(member):
            frame = msgspec.json.decode(line)
            book.update(frame)
            counts[frame["action"]] += 1
            if not START <= book.at_ms < START + DAY:
                raise Rejected("盘口记录时间越界")
            second = book.at_ms // 1000
            if second == previous:
                continue
            previous = second
            bid, ask = book.best()
            mid = (bid + ask) / 2
            quotes[second] = (mid, book.at_ms)
            if second % 60:
                continue
            spreads.append((ask - bid) / mid)
            for side in (Side.LONG, Side.SHORT):
                unbounded = book.walk(side, D(100), None)
                if unbounded.quantity == 100:
                    impact.append(side * (unbounded.average - mid) / mid)
                for cap in (D(".001"), D(".002"), D(".003"), D(".005")):
                    sim = book.walk(side, D(100), mid * (1 + cap * side))
                    total[str(cap)] += 1
                    label = "全成" if sim.quantity == 100 else "部分" if sim.quantity else "零成交"
                    fills[str(cap), label] += 1
                    for delay in (0, 1, 2, 3):
                        prior = quotes.get(second - delay)
                        if not prior or abs(book.at_ms - prior[1] - delay * 1000) > 100:
                            continue
                        limit = prior[0] * (1 + cap * side)
                        depth = book.walk(side, D(100000), limit)
                        for amount in (100, 10000, 100000):
                            outcome = (
                                "全成"
                                if depth.quantity >= amount
                                else "部分"
                                if depth.quantity
                                else "零成交"
                            )
                            scenarios[delay, str(cap), amount, outcome] += 1
    sweep = {}
    for seconds in (1, 2, 3):
        moves = [
            abs(quotes[t + seconds][0] / p - 1)
            for t, (p, ms) in quotes.items()
            if t + seconds in quotes and abs(quotes[t + seconds][1] - ms - seconds * 1000) <= 100
        ]
        sweep[seconds] = {
            "有效配对": len(moves),
            "绝对变动P99": pct(moves, 990),
            "绝对变动P99.5": pct(moves, 995),
        }
    return {
        "品种": SYMBOL,
        "来源": SAMPLES,
        "摘要": [sha256(f.read_bytes()).hexdigest() for f in (trades, archive)],
        "逐笔范围": [START - 8 * HOUR, START + 16 * HOUR],
        "盘口范围": [START, START + DAY],
        "逐笔条数": len(ids),
        "有成交的分钟数": len(by_minute),
        "交集内逐笔条数": overlap,
        "盘口帧": dict(counts),
        "有更新的整分钟样本数": len(spreads),
        "中位相对价差": pct(spreads, 500),
        "百张相对中间价冲击P99": pct(impact, 990),
        "延迟观察": sweep,
        "百张限价静态试算": {
            cap: {label: fills[cap, label] for label in ("全成", "部分", "零成交")} for cap in total
        },
        "压力测试": [
            {
                "延迟秒": d,
                "偏差": cap,
                "张数": n,
                **{k: scenarios[d, cap, n, k] for k in ("全成", "部分", "零成交")},
            }
            for d in (0, 1, 2, 3)
            for cap in total
            for n in (100, 10000, 100000)
        ],
        "限制": "整分钟首个有效盘口双向试算，延迟配对允许 100 毫秒误差，交易所不接收订单。未建模排队、撤单竞争、标记价基差和网络失联。缺少序号，无法独立证明增量无遗漏。单品种单日不能批准任何风控阈值。",
    }


if __name__ == "__main__":
    print(
        json.dumps(
            evaluate(Path(setting("AUTOSALI_SAMPLE", "data/sample"))), indent=2, ensure_ascii=False
        )
    )
