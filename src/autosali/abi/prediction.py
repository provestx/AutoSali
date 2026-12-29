"""有界、已安装的特征和线性算子。签名包仅提供纯数值与已知向量。"""

import re
from dataclasses import dataclass
from decimal import Decimal

from autosali.strategies.contract import fields, number, semver
from autosali.updates import data_model
from autosali.updates.payload import require

from .contracts import (
    ABI,
    LIST,
    OPEN,
    OUTPUTS,
    PREDICTION,
    TRANSFER,
    Capability,
    Grid,
    Prediction,
    period,
    symbols,
    validity,
)


@dataclass(frozen=True, slots=True)
class Specification:
    heads: tuple
    native: tuple[str, ...]
    external: tuple[str, ...]
    universe: str
    first: int
    until: int
    preferred: int

    @classmethod
    def parse(cls, m):
        fields(
            m,
            "id",
            "version",
            "schema",
            "minProtocol",
            "beforeProtocol",
            "runtime",
            "purpose",
            "heads",
            "native",
            "extrapolated",
            "universe",
            "validFromMs",
            "validUntilMs",
            "defaultHorizonSeconds",
        )
        require(m["id"] == "provmo" and m["schema"] == PREDICTION, "预测格式不受支持")
        semver(m["version"])
        require(
            semver(m["minProtocol"]) == semver(ABI) < semver(m["beforeProtocol"]), "预测协议不兼容"
        )
        require(m["runtime"] in (data_model.RUNTIME, data_model.STANDARDIZED), "不支持所需推理算子")
        require(m["purpose"] == "offline", "该读取器仅核准隔离模拟，禁止账户执行")
        validity(m["validFromMs"], m["validUntilMs"])
        native = symbols(m["native"])
        external = symbols(m["extrapolated"], required=False)
        symbols(native + external)
        require(m["universe"] == LIST or (m["universe"] == OPEN and not external), "外推声明冲突")
        require(type(m["heads"]) is list and 1 <= len(m["heads"]) <= 8, "模型头为空或超限")
        heads = {}
        for row in m["heads"]:
            fields(row, "horizonSeconds", "barSeconds", "inputs", "outputs", "lookback")
            h = period(row["horizonSeconds"])
            require(
                h not in heads and type(row["barSeconds"]) is int and row["barSeconds"] == 60,
                "重复时效或不支持的行情间隔",
            )
            number(row["lookback"], 2, 61)
            require(row["outputs"] == list(OUTPUTS), "缺少独立概率、方向、收益或风险区间")
            items = row["inputs"]
            require(type(items) is list and 1 <= len(items) <= 32, "输入为空或超限")
            inputs = []
            for item in items:
                match = type(item) is str and re.fullmatch(r"([A-Za-z]+)\.([1-9][0-9]?)", item)
                require(
                    match
                    and match[1] in data_model.FEATURES - {"ethReturn"}
                    and int(match[2]) < row["lookback"],
                    "不支持的目标币特征或窗口",
                )
                inputs.append((match[1], int(match[2])))
            require(len(set(inputs)) == len(inputs), "重复输入")
            heads[h] = data_model.Head(
                h,
                row["lookback"],
                tuple(inputs),
                OUTPUTS,
                m["runtime"] == data_model.STANDARDIZED,
                61,
            )
        preferred = period(m["defaultHorizonSeconds"])
        require(preferred in heads, "模型未声明首选周期")
        return cls(
            tuple(heads.values()),
            native,
            external,
            m["universe"],
            m["validFromMs"],
            m["validUntilMs"],
            preferred,
        )


@dataclass(frozen=True, slots=True)
class Predictor:
    spec: Specification
    model: data_model.Snapshot

    def capability(self, horizon):
        self.model.head(horizon)
        s = self.spec
        return Capability(
            self.model.digest,
            self.model.version,
            Grid(horizon),
            s.native,
            s.external,
            s.first,
            s.until,
            "offline",
            s.universe,
        )

    def predict(self, symbol, horizon, target, issued, bars):
        cap = self.capability(horizon)
        mode = cap.route(symbol, target)
        head, _, _ = self.model.head(horizon)
        require(type(bars) is list and len(bars) == head.lookback, "目标币行情长度不符")
        closes, volumes = [], []
        for i, bar in enumerate(bars):
            fields(bar, "symbol", "openMs", "confirmed", "readyMs", "close", "volume")
            start = target - (len(bars) + 1 - i) * 60000
            require(
                bar["symbol"] == symbol
                and bar["confirmed"] is True
                and type(bar["openMs"]) is type(bar["readyMs"]) is int
                and bar["openMs"] == start
                and start + 60000 <= bar["readyMs"] <= target - 10000,
                "目标币不符、分钟线未确认、断档或迟到",
            )
            for k in ("close", "volume"):
                require(type(bar[k]) in (str, int) and len(str(bar[k])) <= 40, "行情值异常")
            closes.append(bar["close"])
            volumes.append(bar["volume"])
        result = self.model.score(horizon, closes, volumes)["outputs"]
        p, direction, mean, lo, mid, hi = (Decimal(result[k]) / data_model.PPM for k in OUTPUTS)
        src = data_model.STANDARDIZED if head.standardized else data_model.RUNTIME
        return Prediction(
            cap.digest,
            cap.version,
            symbol,
            horizon,
            target,
            target - 60000,
            issued,
            min(target + cap.grid.step, cap.until),
            mode,
            "unvalidated-transfer" if mode == TRANSFER else "native-demo",
            cap.scope,
            p,
            bool(direction),
            Decimal(result["direction"]),
            mean,
            lo,
            mid,
            hi,
            src,
            src,
            (src,),
        ).check(cap, symbol, target)


def load(entry, spec, obj):
    model = data_model.load(
        entry["digest"],
        entry["manifest"]["version"],
        spec.heads,
        obj["weights"],
        obj["vectors"],
        spec.preferred,
    )
    for vector in obj["vectors"].values():
        out = vector["expected"]
        require(
            0 < out["pUp"] < data_model.PPM and out["q05Bps"] <= out["q50Bps"] <= out["q95Bps"],
            "模型向量概率或分位数无效",
        )
    return Predictor(spec, model)
