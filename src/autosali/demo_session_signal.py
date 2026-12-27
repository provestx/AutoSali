"""区分冻结模型的历史复算与模拟会话意图。二者均不携带交易凭证。"""

import json
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from .ledger.types import Entry
from .market import DAY, HOUR, candle
from .models import Candle
from .okx.wire import Rejected, check_symbol
from .risk.portfolio import StudyLimits
from .updates.inference import probability
from .updates.payload import PIN, decode, read, sha, trusted

MODEL = "ProvMO 0.1"
RESEARCH_ONLY = (
    "ProvMO 0.1 仅限历史研究。展示 UTC 零点起未来 24 小时的历史预测，"
    "没有获准的模拟盘模型，未提交委托。"
)


@dataclass(frozen=True, slots=True)
class Forecast:
    symbol: str
    at_ms: int
    probability_up: float
    close: Decimal
    model_sha256: str | None = None
    inputs: tuple[str, ...] = ()

    def evidence(self, generated: int, *, historical: bool, fixture: bool) -> dict:
        source = (
            "fixture"
            if fixture
            else ("provmo_holdout24" if historical else "okx_public_history_candles_1H")
        )
        kind = (
            "historical_replay"
            if historical
            else ("prospective" if self.at_ms - HOUR <= generated < self.at_ms else "late")
        )
        digest = (
            sha(json.dumps(self.inputs, separators=(",", ":")).encode()) if self.inputs else None
        )
        # 同一版模型、样本和输入跨重启沿用预测编号。会话内的每个决策另有独立编号。
        identity = f"AutoSali/{source}/{self.model_sha256}/{self.symbol}/{self.at_ms}/{digest}"
        return {
            "predictionId": uuid5(NAMESPACE_URL, identity).hex,
            "instId": check_symbol(self.symbol),
            "signalAt": self.at_ms,
            "generatedAt": generated,
            "modelSha256": self.model_sha256,
            "inputStart": self.at_ms - 26 * HOUR,
            # 兼容观察端原有的末根开盘时刻，另记真实窗口右界（不含）。
            "inputEnd": self.at_ms - 2 * HOUR,
            "inputEndExclusive": self.at_ms - HOUR,
            "inputSha256": digest,
            "inputCloses": list(self.inputs) or None,
            "targetStart": self.at_ms,
            "targetEnd": self.at_ms + DAY,
            "dataSource": source,
            "predictionKind": kind,
            "probabilityUp": format(Decimal(str(self.probability_up)), "f"),
            "referencePx": format(self.close, "f"),
        }


@dataclass(frozen=True, slots=True)
class Proposal:
    """可执行意图单独携带风控输入，不能从概率或历史预测隐式构造。"""

    entry: Entry
    limits: StudyLimits
    quote_ms: int


@dataclass(frozen=True, slots=True)
class Decision:
    forecast: Forecast
    reason: str
    proposal: Proposal | None = field(default=None, repr=False)


def research_decision(home: Path) -> Decision:
    """0.1 仅展示已安装包内经摘要验证的历史样本，不让外部行情进入离线模型。"""
    # 延后导入，避免本机控制服务与更新器互相导入。
    from .updates.manager import Manager

    space = home / "updates"
    folder = space / "models" / PIN
    if space.is_symlink() or folder.parent.is_symlink():
        raise Rejected("模型目录异常，已停止推理")
    if decode(read(space / "state.json", 131072)).get("model") != PIN:
        raise Rejected("请先核实已安装的 ProvMO 0.1")
    card = Manager.verify_copy(folder, PIN)
    sample = card["replay"]
    symbol, date = sample["sampleId"].split("@")
    at = int(datetime.fromisoformat(date).replace(tzinfo=UTC).timestamp()) * 1000
    # 复算输入来自已核验的纯数据包。最后一根特征收盘只供解释，不能作为委托报价。
    raw = read(folder / "inputs.json")
    trusted(raw, card["manifest"]["files"]["inputs.json"]["sha256"])
    rows = decode(raw)["rows"]
    row = next(r for r in rows if r[:3] == [symbol, at, "ok"])
    prediction = Forecast(
        check_symbol(symbol),
        at,
        sample["probability"],
        Decimal(str(row[-1])),
        card["manifest"]["files"]["model.json"]["sha256"],
        tuple(format(Decimal(str(x)), "f") for x in row[3:]),
    )
    return Decision(prediction, RESEARCH_ONLY)


def closed_hours(symbol: str, at_ms: int, rows: list) -> list[Candle]:
    """按开盘时间提取每日 UTC 零点的输入。拒绝错位、未来、未确认及冲突数据。"""
    check_symbol(symbol)
    if type(at_ms) is not int or at_ms <= 26 * HOUR or at_ms % DAY:
        raise Rejected("推理时间须对齐 UTC 零点")
    found = {}
    for row in rows:
        bar = candle(row, symbol, HOUR)
        if bar.start_ms == at_ms and not bar.confirmed:
            continue
        if not bar.confirmed or bar.end_ms > at_ms:
            raise Rejected("小时行情未确认或来自未来")
        if found.setdefault(bar.start_ms, bar) != bar:
            raise Rejected("同一小时收到冲突行情")
    try:
        return [found[at_ms - index * HOUR] for index in range(26, 1, -1)]
    except KeyError:
        raise Rejected("推理窗口过期或有缺口") from None


def forecast(weights: dict, symbol: str, at_ms: int, rows: list) -> Forecast:
    """按既有数学函数核对独立测试输入，不加载或放行研究包。"""
    if weights.get("purpose") == "offline_history_only":
        raise Rejected(RESEARCH_ONLY)
    bars = closed_hours(symbol, at_ms, rows)
    p = probability(weights, [float(bar.close) for bar in bars])
    if not math.isfinite(p) or not 0 <= p <= 1:
        raise Rejected("模型输出不在概率范围内")
    return Forecast(
        symbol,
        at_ms,
        p,
        bars[-1].close,
        sha(json.dumps(weights, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()),
        tuple(format(bar.close, "f") for bar in bars),
    )
