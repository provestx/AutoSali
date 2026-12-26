"""压缩日包校验与分日列式缓存。分钟价格、成交量和资金费全程为 Decimal。"""

import json
import re
import zipfile
from decimal import Decimal
from pathlib import Path

import polars as pl

from autosali.market import DAY, FIVE, HOUR
from autosali.okx.wire import Rejected

from .files import MODULES, Daily, validate

MINUTE = 60000
PRICES = ["open", "high", "low", "close"]
COLUMNS = [*PRICES, "vol", "vol_ccy", "vol_quote"]
EXACT = pl.Decimal(38, 18)
SYMBOL = "instrument_name"


def read_day(root: Path, record: dict) -> tuple[Daily, pl.DataFrame]:
    item = Daily(record["module"], record["start"], record["filename"], record["url"])
    path = root / item.filename
    if validate(path, item) != record.get("digest"):
        raise Rejected("历史归档摘要与清单不符")
    with zipfile.ZipFile(path) as z:
        frame = pl.read_csv(z.read(z.namelist()[0]), infer_schema=False)
    return item, frame


def normalize(raw: pl.DataFrame, day: Daily) -> pl.DataFrame:
    rates = day.module == "3"
    fields = ["funding_rate"] if rates else COLUMNS
    t = "funding_time" if rates else "open_time"
    if raw.columns != [SYMBOL, *fields, t, *([] if rates else ["confirm"])]:
        raise Rejected("归档表头异常")
    if raw.null_count().sum_horizontal().item():
        raise Rejected("归档出现空值")
    frame = raw.filter(pl.col(SYMBOL).str.contains(r"^[A-Z0-9]{1,40}-USDT-SWAP$"))
    if rates:
        values = []
        for value in frame["funding_rate"]:
            if value == "None":
                values.append(None)
            elif re.fullmatch(r"-?[0-9]{1,20}(?:\.[0-9]{1,18})?(?:[Ee]-?[0-9]{1,2})?", value):
                values.append(format(Decimal(value), "f"))
            else:
                raise Rejected("未识别的归档资金费率")
        frame = frame.with_columns(pl.Series("funding_rate", values, dtype=pl.String))
    if not frame.height:
        raise Rejected("日包没有可读的 USDT 合约")
    if frame.select(
        pl.any_horizontal(
            [~pl.col(k).str.contains(r"^-?[0-9]{1,20}(\.[0-9]{1,18})?$") for k in fields]
        ).any()
    ).item():
        raise Rejected("价格或成交量超出无损精度")
    frame = frame.with_columns(pl.col(fields).cast(EXACT), pl.col(t).cast(pl.Int64)).rename(
        {t: "ms", SYMBOL: "symbol"}
    )
    if frame.select(
        (
            (pl.col("ms") < day.start)
            | (pl.col("ms") >= day.start + DAY)
            | (pl.col("ms") % MINUTE != 0)
        ).any()
    ).item():
        raise Rejected("归档日期越界或时间未对齐")
    frame = frame.sort("symbol", "ms")
    if frame.select(
        (
            (pl.col("symbol") == pl.col("symbol").shift()) & (pl.col("ms") == pl.col("ms").shift())
        ).any()
    ).item():
        raise Rejected("归档时间点重复")
    if rates:
        return frame
    valid = (
        (pl.col("confirm") == "1")
        & (pl.col("low") > 0)
        & (pl.col("low") <= pl.min_horizontal("open", "close"))
        & (pl.col("high") >= pl.max_horizontal("open", "close"))
        & (pl.min_horizontal("vol", "vol_ccy", "vol_quote") >= 0)
    )
    return frame.filter(valid).drop("confirm")


def aggregate(frame: pl.DataFrame, interval: int) -> pl.DataFrame:
    if interval not in (FIVE, HOUR):
        raise Rejected("不支持的聚合周期")
    bucket = pl.col("ms") - pl.col("ms") % interval
    return (
        frame.with_columns(bucket.alias("ms"))
        .group_by("symbol", "ms", maintain_order=True)
        .agg(
            pl.col("open").first(),
            pl.col("high").max(),
            pl.col("low").min(),
            pl.col("close").last(),
            pl.col("vol", "vol_ccy", "vol_quote").sum(),
            pl.len().alias("length"),
        )
        .filter(pl.col("length") == interval // MINUTE)
        .drop("length")
    )


def index(root: Path) -> dict:
    result = json.loads((root / "manifest.json").read_text())
    start, end = result["start"], result["end"]
    expected = {(m, t) for m in MODULES for t in range(start, end, DAY)}
    if (
        not expected
        or result["missing"]
        or len(result["files"]) != len(expected)
        or {(x["module"], x["start"]) for x in result["files"]} != expected
    ):
        raise Rejected("日包缺失或重复，不能生成冻结输入")
    return result


def prepare(root: Path, progress=None) -> dict:
    manifest = index(root)
    folder = root / "parquet"
    folder.mkdir(exist_ok=True)
    totals = {"分钟线": 0, "五分钟线": 0, "小时线": 0, "资金费": 0, "未纳入的原始行": 0}
    coverage = []
    for record in manifest["files"]:
        item, raw = read_day(root, record)
        current = normalize(raw, item)
        totals["未纳入的原始行"] += raw.height - current.height
        prefix = folder / str(item.start)
        if item.module == "3":
            missing = current["funding_rate"].null_count()
            totals["资金费缺值"] = totals.get("资金费缺值", 0) + missing
            totals["资金费"] += current.height - missing
            current.write_parquet(prefix.with_suffix(".rates.parquet"))
        else:
            five = aggregate(current, FIVE)
            hours = aggregate(current, HOUR)
            totals["分钟线"] += current.height
            totals["五分钟线"] += five.height
            totals["小时线"] += hours.height
            current.write_parquet(prefix.with_suffix(".1m.parquet"))
            five.write_parquet(prefix.with_suffix(".5m.parquet"))
            hours.write_parquet(prefix.with_suffix(".1H.parquet"))
            coverage.extend(
                current.group_by("symbol")
                .agg(
                    pl.col("ms").min().alias("first"),
                    pl.col("ms").max().alias("last"),
                    pl.len().alias("rows"),
                )
                .with_columns(pl.lit(item.start, dtype=pl.Int64).alias("day"))
                .to_dicts()
            )
        if progress:
            progress(item.filename, current.height)
    table = pl.DataFrame(coverage).sort("symbol", "day")
    table.write_parquet(folder / "coverage.parquet")
    totals["有分钟记录的合约数"] = table["symbol"].n_unique()
    totals["起点"] = manifest["start"]
    totals["终点"] = manifest["end"]
    (folder / "summary.json").write_text(json.dumps(totals, ensure_ascii=False, indent=2) + "\n")
    return totals
