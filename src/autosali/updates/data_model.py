"""预装的有限线性读取器。只处理匿名收盘价和成交量，结果限研究。"""

import itertools
import math
import re
from dataclasses import dataclass, replace

from .components import fields, number
from .payload import require

SCHEMA = "provmo.heads.v1"
FLEXIBLE = "provmo.heads.v2"
RUNTIME = "linear-ppm.v1"
STANDARDIZED = "standardized-linear-ppm.v1"
# 能力由宿主定义。模型声明时效，不能自授观察或执行权限。
OBSERVATION = frozenset((180, 900))
OFFLINE = frozenset((300, 1800))
WINDOWS = {86400: (3600, 25), **{h: (60, 61) for h in OBSERVATION | OFFLINE}}
FEATURES = {
    "logReturn",
    "rms",
    "volumeRatio",
    "rangePosition",
    "upFraction",
    "simpleReturn",
    "simpleRms",
    "ethReturn",
}
OUTPUTS = {"pUp", "returnBps", "direction"}
PPM = 1_000_000


@dataclass(frozen=True, slots=True)
class Head:
    horizon: int
    lookback: int
    inputs: tuple
    outputs: tuple
    standardized: bool
    capacity: int = 0

    @property
    def needs_eth(self):
        return any(name == "ethReturn" for name, _ in self.inputs)


def validate_heads(manifest):
    flexible = manifest.get("schema") == FLEXIBLE
    fields(
        manifest,
        "schema",
        "id",
        "version",
        "minProtocol",
        "beforeProtocol",
        "runtime",
        "purpose",
        "heads",
        *(["defaultHorizonSeconds"] if flexible else []),
    )
    require(flexible or manifest["schema"] == SCHEMA, "不支持此模型格式")
    require(manifest["runtime"] in (RUNTIME, STANDARDIZED), "缺少所需推理运行时，不会自动安装")
    require(manifest["purpose"] == "research-only", "只允许研究对照模型")
    heads = manifest["heads"]
    if flexible:
        require(type(heads) is list and 1 <= len(heads) <= len(WINDOWS), "研究头为空或超限")
    else:
        require(type(heads) is list and len(heads) == 2, "必须同时声明 24 小时和 180 秒")
    result = {}
    for head in heads:
        fields(head, "horizonSeconds", "barSeconds", "lookback", "inputs", "outputs")
        h = head["horizonSeconds"]
        require(
            type(h) is int and h in (WINDOWS if flexible else (180, 86400)) and h not in result,
            "预测时效不支持或重复",
        )
        bar, maximum = WINDOWS[h]
        number(head["barSeconds"], bar, bar)
        count = head["lookback"]
        number(count, 2, maximum)
        inputs, outputs = head["inputs"], head["outputs"]
        for values in (inputs, outputs):
            require(
                type(values) is list
                and 0 < len(values) <= 32
                and all(type(x) is str for x in values)
                and len(set(values)) == len(values),
                "特征或输出为空、超限或重复",
            )
        require("pUp" in outputs and set(outputs) <= OUTPUTS, "缺少概率或不支持所需输出")
        specs = []
        for item in inputs:
            match = re.fullmatch(r"([A-Za-z]+)\.([1-9][0-9]?)", item)
            require(
                match and match[1] in FEATURES and int(match[2]) < count,
                "所需输入特征或历史长度不可用",
            )
            if match[1] == "ethReturn":
                require(bar == 60 and int(match[2]) <= 30, "ETH 参考输入只提供对齐的 31 根分钟线")
            specs.append((match[1], int(match[2])))
        result[h] = Head(
            h, count, tuple(specs), tuple(outputs), manifest["runtime"] == STANDARDIZED
        )
    if flexible:
        default = manifest["defaultHorizonSeconds"]
        require(
            type(default) is int and default in result and default in OBSERVATION,
            "默认研究周期缺失或不支持在线观察",
        )
    return tuple(result.values())


def feature(name, length, prices, volumes, eth):
    p = prices[-length - 1 :]
    if name == "ethReturn":
        return eth[-1] / eth[-length - 1] - 1
    if name == "simpleReturn":
        return p[-1] / p[0] - 1
    if name == "simpleRms":
        return math.sqrt(math.fsum((b / a - 1) ** 2 for a, b in itertools.pairwise(p)) / length)
    if name == "volumeRatio":
        return volumes[-1] * length / math.fsum(volumes[-length - 1 : -1]) - 1
    if name == "rangePosition":
        a, b = min(p), max(p)
        return (p[-1] - a) / (b - a) - 0.5 if b > a else 0.0
    if name == "logReturn":
        return math.log(p[-1] / p[0])
    changes = [math.log(y / x) for x, y in itertools.pairwise(p)]
    if name == "upFraction":
        return sum(x > 0 for x in changes) / length
    require(name == "rms")
    return math.sqrt(math.fsum(x * x for x in changes) / length)


@dataclass(frozen=True, slots=True)
class Snapshot:
    digest: str
    version: str
    layers: tuple
    observation: int

    @property
    def horizons(self):
        return tuple(spec.horizon for spec, _, _ in self.layers)

    def observing(self, seconds):
        require(
            type(seconds) is int and seconds in OBSERVATION and seconds in self.horizons,
            "该周期未通过本机观察能力核验",
        )
        return replace(self, observation=seconds)

    def head(self, horizon):
        require(type(horizon) is int and horizon in self.horizons, "模型未声明该预测时效")
        return next(item for item in self.layers if item[0].horizon == horizon)

    def score(self, horizon, closes, volumes, *, eth_closes=()):
        spec, layer, normalization = self.head(horizon)
        require(
            len(closes) == len(volumes)
            and spec.lookback <= len(closes) <= (spec.capacity or WINDOWS[horizon][1]),
            "输入历史不足或不对齐",
        )
        c, v = ([float(x) for x in series[-spec.lookback :]] for series in (closes, volumes))
        require(len(eth_closes) == (31 if spec.needs_eth else 0), "参考币历史不完整或未声明")
        eth = [float(x) for x in eth_closes]
        require(all(1e-30 <= x <= 1e30 for x in c + v + eth), "输入值不在有效范围内")
        values = [feature(name, n, c, v, eth) for name, n in spec.inputs]
        if normalization:
            values = [
                min(6.0, max(-6.0, (x * PPM - center) / scale))
                for x, (center, scale) in zip(values, normalization, strict=True)
            ]
        inputs = [1, *values]
        output = {}
        for name, weights in zip(spec.outputs, layer, strict=True):
            value = math.fsum(w * x for w, x in zip(weights, inputs, strict=True)) / PPM
            require(math.isfinite(value), "推理结果异常")
            if name == "pUp":
                exp = math.exp(-abs(value))
                output[name] = round(PPM * (1 if value >= 0 else exp) / (1 + exp))
            elif name == "direction":
                output[name] = 1 if value > 0 else 0
            else:
                require(abs(value) <= 10000, "预测收益超限")
                output[name] = round(value * PPM)
        return {
            "version": self.version,
            "digest": self.digest,
            "horizonSeconds": horizon,
            "outputs": output,
            "executionEnabled": False,
            "trainingEligible": False,
        }


def load(digest, version, heads, weights, vectors, observation):
    keys = [str(h.horizon) for h in heads]
    fields(weights, *keys)
    fields(vectors, *keys)
    layers = []
    for head in heads:
        layer = weights[str(head.horizon)]
        normalization = ()
        if head.standardized:
            fields(layer, "centerPpm", "scalePpm", *head.outputs)
            center, scale = layer["centerPpm"], layer["scalePpm"]
            for values, lower in ((center, -(10**12)), (scale, 1)):
                require(type(values) is list and len(values) == len(head.inputs), "标准化维度不符")
                for x in values:
                    number(x, lower, 10**12)
            normalization = tuple(zip(center, scale, strict=True))
        else:
            fields(layer, *head.outputs)
        for name in head.outputs:
            row = layer[name]
            require(type(row) is list and len(row) == 1 + len(head.inputs), "模型维度不符")
            for w in row:
                number(w, -(10**12), 10**12)
        layers.append((head, tuple(tuple(layer[key]) for key in head.outputs), normalization))
    model = Snapshot(digest, version, tuple(layers), observation)
    for head in heads:
        vector = vectors[str(head.horizon)]
        fields(vector, "closes", "volumes", "expected", *(["ethCloses"] if head.needs_eth else []))
        fields(vector["expected"], *head.outputs)
        lengths = {"closes": head.lookback, "volumes": head.lookback}
        if head.needs_eth:
            lengths["ethCloses"] = 31
        for name, count in lengths.items():
            series = vector[name]
            require(type(series) is list and len(series) == count)
            for x in series:
                number(x, 1, 10**15)
        expected = vector["expected"]
        require(
            all(type(x) is int for x in expected.values())
            and model.score(
                head.horizon,
                vector["closes"],
                vector["volumes"],
                eth_closes=vector.get("ethCloses", ()),
            )["outputs"]
            == expected,
            "模型已知向量复算失败",
        )
    return model
