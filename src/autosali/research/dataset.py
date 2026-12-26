"""离线探索样本。资产类别采用显式研究范围，绝不拿今天的可用清单回填历史。"""

import itertools
from dataclasses import dataclass, field
from decimal import Decimal as D
from pathlib import Path
from statistics import median

import numpy as np
import polars as pl

from autosali.market import DAY, FIVE, HOUR
from autosali.models import Candle, Instrument
from autosali.okx.notices import banned_at
from autosali.okx.wire import Rejected
from autosali.risk.monitor import Monitor, decision
from autosali.strategy import Hourly, Score
from autosali.universe import Pool, turnover7

from .prepare import MINUTE, index

# 人工限定研究样本；名称本身不证明某时刻的交易状态、子账户资格或类别变更。
ASSETS = """BTC ETH XRP BNB SOL DOGE TRX ADA BCH LINK AVAX HYPE XLM SUI ZEC LTC HBAR
SHIB UNI DOT AAVE PEPE NEAR ETC ICP FIL WLD ATOM ARB OP POL LDO CRV TAO ENA INJ
APT RENDER QNT SAND STX AXS GALA ORDI APE ALGO FET IMX DYDX GRT DASH IOTA XTZ
SNX CELO CFX SEI TIA FLOKI ZEN EGLD SUSHI 1INCH CHZ THETA ENS COMP KSM LPT
ZIL MASK MINA YFI ENJ NEO GMT BAND LUNA RVN BAT ETHFI AR TRUMP BONK WIF PENDLE
JUP RAY BOME PNUT SOPH GOAT NEIRO PYTH ONDO PENGU STRK MOVE VIRTUAL
PUMP EIGEN WOO BLUR GMX ZRO ZK ETHW DOGS OKB JTO MOODENG PEOPLE FARTCOIN"""
COHORT = tuple(sorted({s + "-USDT-SWAP" for s in ASSETS.split()}))
PRICE_SCALE = 10**12
VOL_SCALE = 10**6


@dataclass(frozen=True, slots=True)
class Baseline:
    refresh_hours: int = 24
    confirmations: int = 1
    atr_period: int = 14
    volume_multiple: D | None = None


@dataclass
class Tape:
    start: int
    end: int
    training_end: int
    hourly: dict[str, dict[int, Candle]] = field(default_factory=dict)
    instruments: dict[str, Instrument] = field(default_factory=dict)
    rates: dict[int, dict[str, D | None]] = field(default_factory=dict)
    moves: dict[str, dict[int, int | None]] = field(default_factory=dict)
    scores: dict[int, dict[str, Score]] = field(default_factory=dict)
    members: dict[int, tuple[str, ...]] = field(default_factory=dict)
    levels: dict[int, int | None] = field(default_factory=dict)
    minute: dict[str, np.ndarray] = field(default_factory=dict)
    changes: dict[int, tuple[str, ...]] = field(default_factory=dict)

    def returns(self, symbol: str, end: int, length: int) -> tuple[D, ...]:
        history = self.hourly[symbol]
        try:
            values = [history[t].close for t in range(end - length * HOUR, end + HOUR, HOUR)]
        except KeyError as exc:
            raise Rejected("收益率历史缺失") from exc
        return tuple(b / a - 1 for a, b in itertools.pairwise(values))

    def quote(self, symbol: str, at: int) -> tuple[D, D, D, D, D] | None:
        if not self.start <= at < self.end or at % MINUTE or symbol not in self.minute:
            return None
        row = self.minute[symbol][(at - self.start) // MINUTE]
        if not row[0]:
            return None
        return (*[D(int(x)) / PRICE_SCALE for x in row[:4]], D(int(row[4])) / VOL_SCALE)


def infer(symbol: str, rows: list[tuple]) -> Instrument | None:
    """在该品种最早可用日的已收盘小时数据中估计面值与观察精度，仅供成本敏感性试验。"""
    if not rows:
        return None
    faces = {ccy / vol for _, _, _, _, _, vol, ccy, _ in rows if vol > 0 and ccy > 0}
    if len(faces) != 1:
        return None
    tick = min(
        D(1).scaleb(min(0, x.normalize().as_tuple().exponent)) for row in rows for x in row[1:5]
    )
    lot = min(D(1).scaleb(min(0, row[5].normalize().as_tuple().exponent)) for row in rows)
    return Instrument(symbol, faces.pop(), lot, lot, tick, D(2), rows[0][0])


def _read(folder: Path, t: int, suffix: str):
    return pl.read_parquet(folder / f"{t}.{suffix}.parquet").filter(pl.col("symbol").is_in(COHORT))


def _candles(frame: pl.DataFrame, interval: int):
    for s, ms, o, h, low, c, v in frame.select(
        "symbol", "ms", "open", "high", "low", "close", "vol_quote"
    ).iter_rows():
        yield Candle(s, ms, interval, o, h, low, c, v, True)


def build(root: Path, baseline: Baseline, *, include_holdout=False, progress=None) -> Tape:
    if baseline.refresh_hours not in (6, 24, 168) or baseline.confirmations not in (1, 2):
        raise Rejected("换池参数无效")
    manifest = index(root)
    folder = root / "parquet"
    start, stop = manifest["start"], manifest["end"]
    cutoff = start + ((stop - start) // DAY * 4 // 5) * DAY
    end = stop if include_holdout else cutoff
    if cutoff - start <= 31 * DAY:
        raise Rejected("历史窗口不足以预热并分离保留期")
    tape = Tape(start, end, cutoff)
    monitors = {s: Monitor(s) for s in COHORT}
    tape.hourly = {s: {} for s in COHORT}
    tape.moves = {s: {} for s in COHORT}
    first_day = {}
    for t in range(start, end, DAY):
        hours = _read(folder, t, "1H")
        for c in _candles(hours, HOUR):
            tape.hourly[c.symbol][c.end_ms] = c
        for key, df in hours.partition_by("symbol", as_dict=True).items():
            s = key[0]
            if s not in first_day:
                first_day[s] = t
                rows = df.select(
                    "ms", "open", "high", "low", "close", "vol", "vol_ccy", "vol_quote"
                ).rows()
                product = infer(s, rows)
                if product:
                    tape.instruments[s] = product
        for c in _candles(_read(folder, t, "5m"), FIVE):
            tape.moves[c.symbol][c.end_ms] = monitors[c.symbol].update(
                c, volume_multiple=baseline.volume_multiple
            )
        for s, rate, ms in (
            _read(folder, t, "rates").select("symbol", "funding_rate", "ms").iter_rows()
        ):
            tape.rates.setdefault(ms, {})[s] = rate
        if progress:
            progress("行情预热", t)
    calculate(tape, baseline)
    add_minutes(tape, root)
    return tape


def calculate(tape: Tape, baseline: Baseline):
    engines = {s: Hourly(s, atr_period=baseline.atr_period) for s in tape.instruments}
    pool = Pool(0, ())
    tape.changes.clear()
    for t in range(tape.start + HOUR, tape.end + 1, HOUR):
        # 首次换池前只预热技术指标。两次换池之间的熔断和信号使用同一份旧名单。
        for at in range(t - HOUR + FIVE, t + 1, FIVE):
            banned = banned_at(at)
            pool = pool.disable(set(banned))
            obs = {s: tape.moves[s].get(at) for s in (*pool.members, "BTC-USDT-SWAP")}
            tape.levels[at] = decision(pool.members, obs)
        tape.members[t] = pool.members
        current = {s: tape.hourly[s][t] for s in engines if t in tape.hourly[s]}
        relatives = [
            current[s].close / engines[s].rows[-24].close - 1
            for s in pool.members
            if s in current
            and len(engines[s].rows) >= 24
            and engines[s].rows[-1].end_ms == t - HOUR
        ]
        market = median(relatives) if len(relatives) == 30 else None
        scores = {}
        for s, row in current.items():
            result = engines[s].update(row, market)
            if result is not None:
                scores[s] = result
        tape.scores[t] = scores
        if t - tape.start >= 7 * DAY and (t - tape.start) % (baseline.refresh_hours * HOUR) == 0:
            values = {}
            for s in current.keys() - banned_at(t):
                engine = engines[s]
                if len(engine.rows) == 168:
                    metric = turnover7(list(engine.rows), t)
                    if metric > 0:
                        values[s] = metric
            ranked = sorted(values, key=lambda k: (-values[k], k))
            pool = pool.refresh_ranked(t, ranked, confirmations=baseline.confirmations)
            tape.changes[t] = pool.members


def add_minutes(tape: Tape, root: Path):
    """预加载只优化读取，禁止用未来成员参与当时排序。价格与合约量使用可逆定点整数。"""
    needed = {s for members in tape.members.values() for s in members} - set(tape.minute)
    if not needed:
        return
    for symbol in needed:
        tape.minute[symbol] = np.zeros(((tape.end - tape.start) // MINUTE, 5), dtype=np.int64)
    for t in range(tape.start, tape.end, DAY):
        frame = _read(root / "parquet", t, "1m").filter(pl.col("symbol").is_in(needed))
        names = ["open", "high", "low", "close", "vol"]
        scaled = frame.select(
            "symbol", "ms", *[pl.col(k) * (VOL_SCALE if k == "vol" else PRICE_SCALE) for k in names]
        )
        if scaled.select(
            pl.any_horizontal([pl.col(k) != pl.col(k).cast(pl.Int64) for k in names]).any()
        ).item():
            raise Rejected("分钟数据会损失精度")
        scaled = scaled.with_columns(pl.col(names).cast(pl.Int64))
        for key, df in scaled.partition_by("symbol", as_dict=True).items():
            idx = (df["ms"].to_numpy() - tape.start) // MINUTE
            tape.minute[key[0]][idx] = df.select(names).to_numpy()
