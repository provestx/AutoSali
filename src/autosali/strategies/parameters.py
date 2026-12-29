"""只解释本机已实现的方向、逐币退出和硬风险约束。发布包没有执行或授权字段。"""

from dataclasses import asdict, dataclass
from decimal import Decimal

from autosali.updates.components import negotiate

from .contract import encode, fields, matches, number, require, semver, sha
from .portfolio import ENGINE_V4

SCHEMA = "autosali.parameters.v1"
RISK = "isolated-net-no-add-reduce-only.v1"
MODEL = "demo.probability-return.180.v1"
# 研究选择不会扩大此集合。新时效须分别验证模型、执行器和风险约束。
APPROVED_HORIZONS = {(ENGINE_V4, MODEL, RISK): 180}


@dataclass(frozen=True, slots=True)
class Parameters:
    id: str
    version: str
    minProtocol: str
    beforeProtocol: str
    longProbBps: int
    shortProbBps: int
    floorBps: int
    takeProfitBps: int
    stopLossBps: int
    schema: str = SCHEMA
    engine: str = ENGINE_V4
    horizonSeconds: int = 180
    maxPositions: int = 5
    comparisonBps: int = 10
    risk: str = RISK
    modelCapability: str = MODEL

    @classmethod
    def parse(cls, obj):
        fields(obj, *cls.__annotations__)
        negotiate(obj)
        rule = cls(**obj)
        require(rule.schema == SCHEMA and rule.engine == ENGINE_V4, "未支持的策略执行器")
        matches(rule.id, r"[a-z][a-z0-9-]{0,39}")
        semver(rule.version)
        require(rule.risk == RISK, "不支持所需风控能力，禁止放宽风险限制")
        require(rule.modelCapability == MODEL, "未核准此策略要求的模型输出或用途")
        approved = APPROVED_HORIZONS[(rule.engine, rule.modelCapability, rule.risk)]
        require(
            type(rule.horizonSeconds) is int and rule.horizonSeconds == approved,
            "该预测周期尚未核准用于此模拟策略",
        )
        number(rule.maxPositions, 1, 5)
        number(rule.longProbBps, 5050, 6500)
        number(rule.shortProbBps, 3500, 4950)
        require(rule.longProbBps + rule.shortProbBps == 10000, "多空概率门槛不对称")
        number(rule.comparisonBps, 10, 10)
        number(rule.floorBps, 0, 10)
        number(rule.stopLossBps, 1, 60)
        number(rule.takeProfitBps, 1, 120)
        return rule

    @property
    def compatible(self):
        return self == self.parse(asdict(self))

    @property
    def longPercent(self):
        return Decimal(self.longProbBps) / 100

    @property
    def shortPercent(self):
        return Decimal(self.shortProbBps) / 100

    @property
    def digest(self):
        return sha(encode(asdict(self)))

    def entry(self):
        return {"rule": asdict(self), "digest": self.digest, "bytes": len(encode(asdict(self)))}
