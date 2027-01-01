"""离线日档与独立公开结算记录对照。只生成历史基准，不接会话、凭证或执行。"""

import csv
import io
import json
import sys
import time
import zipfile
from decimal import Decimal
from pathlib import Path
from threading import Event
from types import SimpleNamespace

from autosali.abi import demo_flow, flow_install
from autosali.abi.flow_history import replay
from autosali.abi.public_funding import history_funding
from autosali.abi.public_minutes import normalize_page
from autosali.flow_checkpoint import Cache
from autosali.flow_history_feed import History
from autosali.flow_market_feed import HOUR, LENGTH, MINUTE, STEP, Book
from autosali.strategies.contract import encode
from autosali.updates.payload import require, sha


class Archive:
    def __init__(self, root, target):
        self.root = root
        self.specs = json.loads((root / "specs.json").read_bytes())
        self.entries = {
            x["instId"]: x for x in json.loads((root / "instruments.json").read_bytes())["data"]
        }
        from autosali.market_universe import SPEC, _spec

        require(
            all(
                s == dict(zip(SPEC, _spec(self.entries[k], target), strict=True))
                for k, s in self.specs.items()
            ),
            "规格不匹配",
        )
        self.stop = Event()
        self.pages = {k: {} for k in self.specs}
        self.cash = {k: {} for k in self.specs}
        start = target - 104 * STEP - (LENGTH + 1) * MINUTE
        pins = json.loads((root / "pins.json").read_bytes())
        for path in sorted(root.glob("allswap-*.zip")):
            require(
                path.name in pins and sha(path.read_bytes()) == pins[path.name]["sha256"],
                "日档摘要缺失或不匹配",
            )
            with zipfile.ZipFile(path) as z, z.open(path.stem + ".csv") as f:
                rows = csv.reader(io.TextIOWrapper(f))
                next(rows)
                for row in rows:
                    k = row[0]
                    if k not in self.pages:
                        continue
                    if len(row) == 3:
                        stamp = int(row[2])
                        require(stamp not in self.cash[k])
                        self.cash[k][stamp] = Decimal(row[1])
                    else:
                        stamp = int(row[8])
                        if start <= stamp < target:
                            require(stamp not in self.pages[k])
                            self.pages[k][stamp] = [row[8], *row[1:8], row[9]]
        self.at = int(time.time() * 1000)

    def sync(self):
        return int(time.time() * 1000), 0

    def clock(self):
        return self.at, 0

    def bars(self, spec, right, count, *, recent=None):
        self.count += count
        k = spec["instId"]
        rows = [self.pages[k][ts] for ts in range(right - count * MINUTE, right, MINUTE)]
        if recent is not None:
            check = self.root / "recheck" / f"{k}-{right - 120 * MINUTE}.json"
            rows = json.loads(check.read_bytes())["data"]
            require(
                len(rows) == count
                and int(rows[0][0]) == right - MINUTE
                and int(rows[-1][0]) == right - count * MINUTE,
                "复核分页边界错位",
            )
        return normalize_page(k, rows, received_ms=self.at, spec=spec)

    def schedule(self, k, start, end):
        rows = json.loads((self.root / "clocks" / (k + ".json")).read_bytes())["data"]
        dates = []
        for row in reversed(rows):
            stamp = int(row["fundingTime"])
            if start - 9 * HOUR < stamp <= end:
                require(
                    row["instId"] == k and self.cash[k][stamp] == Decimal(row["realizedRate"]),
                    "独立结算不符",
                )
                dates.append(stamp)
        require(dates == sorted(set(dates)) and dates, "日历为空或重复")
        return tuple(dates), self.clock()

    def history(self, k, after, limit):
        rows = json.loads((self.root / "clocks" / (k + ".json")).read_bytes())["data"]
        fees = []
        for row in rows:
            stamp = int(row["fundingTime"])
            if stamp < after and stamp in self.cash[k]:
                fee = history_funding(row, k, received_ms=self.at)
                require(fee.realized_rate == self.cash[k][stamp], "结算明细与日档不符")
                fees.append(fee)
        return sorted(fees, key=lambda f: f.funding_ms, reverse=True)[:limit]

    def batch(self, func, items, *a, **kw):
        result, errors = {}, {}
        for k in items:
            try:
                result[k] = func(k)
            except (ValueError, KeyError, OSError) as exc:
                errors[k] = str(exc)
        if errors:
            print("缺口", len(errors), list(errors.items())[:12])
        return result, errors

    def collect(self, t, cache):
        self.count = 0
        self.history_catalog = (t, (sha(encode(self.entries)), self.at, self.at, 0), self.entries)
        b = Book(self)
        b.prepare(t, self.specs)
        h = History(b, Cache(cache))
        began = time.monotonic()
        h.collect(t, deadline=self.sync()[0] + 6 * STEP)
        print(
            "采集",
            len(h.assets),
            "读取分钟",
            self.count,
            "命中分钟",
            h.hits,
            "秒",
            round(time.monotonic() - began, 3),
        )
        return h


def run(root, fixtures, cache, t):
    cache.mkdir(mode=0o700, exist_ok=False)
    release = fixtures / "release"
    material = demo_flow.inspect(
        (release / "manifest.json").read_bytes(),
        lambda pin: (release / (pin + ".bin")).read_bytes(),
        strategy_raw=encode(json.loads((fixtures / "strategy.json").read_bytes())["intent"]),
    )
    flow_install.directory = lambda: fixtures / "operators"
    pair = SimpleNamespace(kernel=flow_install.kernel(), materials=material)
    feed = Archive(root, t + STEP)
    evidence = []
    for phase in ("首次", "恢复", "下一格"):
        h = feed.collect(t + (phase == "下一格") * STEP, cache)
        began = time.monotonic()
        misses = []
        for i, s in enumerate(h.stamps):
            slot = h.slot(s)

            def compute(stamp=s, x=slot, seen=misses):
                seen.append(stamp)
                return replay(pair, stamp, x, feed.sync)

            result = h.cache.baseline(pair, s, slot, compute)
            if phase == "首次":
                evidence.append(result.pin)
            if phase == "恢复":
                require(result.pin == evidence[i])
            if (i + 1) % 12 == 0:
                print(
                    phase,
                    i + 1,
                    len(slot.window.rank_ids),
                    len(misses),
                    round(time.monotonic() - began, 3),
                )
        if phase == "恢复":
            require(not misses)
        if phase == "下一格":
            require(misses == [h.stamps[-1]])
        del h


if __name__ == "__main__":
    run(*map(Path, sys.argv[1:4]), int(sys.argv[4]))
