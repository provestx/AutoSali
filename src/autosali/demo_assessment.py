"""模拟实验的定时评估。评估频率与模型训练目标相互独立，本模块没有委托入口。"""

from dataclasses import dataclass

from . import demo_experiment as xp
from .demo_session_orders import QUOTE_MS
from .market import DAY, HOUR
from .okx.demo import DemoError
from .okx.wire import Rejected, number
from .updates.payload import require

INTERVAL = 180_000


@dataclass(frozen=True, slots=True)
class Window:
    model: str
    bar: int
    count: int
    horizon: int
    lead: int

    def validate(self, row, target, now):
        end = target - self.lead
        require(
            row.get("model") == self.model
            and row.get("modelSha256") == xp.WEIGHTS
            and row.get("modelDigest") == xp.PIN
            and row.get("instId") == xp.SYMBOL
            and row["inputStart"] == end - self.count * self.bar
            and row["inputEndExclusive"] == end
            and row["targetStart"] == target
            and row["targetEnd"] == target + self.horizon
            and end <= row["receivedAt"] <= row["generatedAt"] <= now < target
            and number(row["probabilityUp"]) <= 1
        )


# 新时域须同时提供独立模型摘要、输入校验、目标及适用性验证，不由 UI 指定。
CURRENT = Window("ProvMO 0.1", HOUR, 25, DAY, HOUR)


def evaluate(
    api,
    journal,
    home,
    account,
    at,
    *,
    pending,
    holding,
    plan,
    active,
    on_fault=None,
    research_model=None,
):
    """本轮只读取已确认行情和刚完成对账的专户。旧输入不重新发报。"""
    t = xp.shadow_target(at)
    daily = t % DAY == 0
    key = xp.forecast_key(t) if daily else xp.shadow_key(t)
    point = {
        "assessedAt": at,
        "nextAt": at + INTERVAL,
        "model": CURRENT.model,
        "barMs": CURRENT.bar,
        "inputCount": CURRENT.count,
        "horizonMs": CURRENT.horizon,
        "cadenceMs": INTERVAL,
        "trainingEligible": False,
    }
    new = None
    try:
        stamp, price = api.evaluation_mark()
        point.update(markAt=stamp, markPx=price)
        if pending:
            point.update(status="pending", reason="原委托仍待确认，不重复提交。")
        elif holding or not account.flat():
            point.update(
                status="holding", reason="存在仓位或挂单，继续核对保护与退出条件，不新增。"
            )
        else:
            row = journal.forecast(key, shadow=not daily)
            if row is None and not daily and active():
                rows, received = api.experiment_hours(t, shadow=True)
                row = new = xp.shadow_prediction(
                    home, rows, received, fixture=journal.fixture, clock=api.account_clock
                )
                if research_model is not None and 86400 in research_model.horizons:
                    # 只取旧读取器已逐根核验的小时线，结果仅附于旁路记录。
                    try:
                        volumes = [x[5] for x in sorted(rows, key=lambda x: int(x[0]))]
                        result = research_model.score(86400, row["inputCloses"], volumes)
                        issued = api.account_clock()
                        if row["generatedAt"] <= issued < t:
                            new["componentShadow"] = dict(result, generatedAtMs=issued)
                    except (ValueError, ArithmeticError, KeyError, TypeError, IndexError):
                        new["componentRejected"] = True
            if row is None:
                point.update(status="daily_wait", reason="日频信号尚未核实，等待完整行情，不提交。")
            else:
                CURRENT.validate(row, t, api.account_clock())
                require(row["forecastKeySha256"] == key)
                if daily:
                    require(row.get("experimentSha256") == xp.CONTRACT)
                    if plan:
                        point.update(
                            status="daily_ready",
                            reason="日频预测已记录，目标起点后仍须通过执行风控。",
                        )
                    else:
                        point.update(
                            status="daily_skip", reason="本轮没有可执行的日频计划，不补发委托。"
                        )
                else:
                    require(
                        row.get("predictionKind") == "hourly_shadow"
                        and row.get("trainingEligible") is False
                    )
                    point.update(status="shadow", reason="滚动预测仅供观察，当前不在日频委托窗口。")
                point.update(
                    generatedAt=row["generatedAt"],
                    targetStart=t,
                    targetEnd=row["targetEnd"],
                    inputEndExclusive=row["inputEndExclusive"],
                    probabilityUp=row["probabilityUp"],
                    forecastKeySha256=key,
                    reused=new is None and row["generatedAt"] < at,
                )
                if not account.balance.available:
                    point.update(status="no_funds", reason="模拟账户无可用资金，不新增。")
        require(at <= api.account_clock() < t and 0 <= api.account_clock() - stamp < QUOTE_MS)
    except (Rejected, ValueError, TypeError, ArithmeticError, KeyError, OSError) as exc:
        if isinstance(exc, DemoError) and exc.kind not in {
            "rate_limit",
            "timeout",
            "network",
            "validation",
            "protocol",
        }:
            raise
        if on_fault:
            on_fault(exc, "market")
        new = None
        for field in (
            "markAt",
            "markPx",
            "probabilityUp",
            "forecastKeySha256",
            "generatedAt",
            "inputEndExclusive",
            "targetStart",
            "targetEnd",
            "reused",
        ):
            point.pop(field, None)
        point.update(status="data_gap", reason="本轮行情、时钟或模型输入未核实，不采用旧信号。")
    return point, new
