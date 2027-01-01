"""模拟盘会话的只读投影。仅信任运行层 demo_events，绝不读取恢复点或离线账本。"""

import re
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from autosali import demo_three_strategy
from autosali.okx.contracts import identifier
from autosali.okx.wire import Rejected, check_symbol, now_ms, number

from . import demo_a13, trade_timeline
from . import demo_research as research

SHANGHAI = ZoneInfo("Asia/Shanghai")


def display_time(ms):
    return (
        datetime.fromtimestamp(ms // 1000, SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")
        + f".{ms % 1000:03d}"
    )


PAGE = 40
SAMPLES = 240
SESSIONS = 100
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
KINDS = ("decision", "order", "fill", "account", "risk", "session")
STATES = {
    "running": "运行中",
    "observing": "运行中 · 仅观察",
    "finishing": "收尾中",
    "started": "已启动",
    "paused": "已暂停",
    "stopped": "已停止",
    "ended": "已结束",
    "blocked": "已阻止",
    "research_only": "仅历史研究",
    "error": "异常",
    "recovering": "对账中",
}
ORDERS = {
    "intent": "委托意图",
    "reserved": "已预占",
    "submitting": "等待受理",
    "accepted": "已受理，成交待核实",
    "live": "挂单中",
    "partially_filled": "部分成交",
    "filled": "委托已全成",
    "canceled": "委托已撤销",
    "mmp_canceled": "平台保护撤单",
    "rejected": "委托被拒",
    "unknown": "委托结果待核实",
}
SIDES = {"buy": "买入", "sell": "卖出", "long": "做多", "short": "做空", "hold": "观望"}


def _balance(at, row):
    positions = research.positions(row)
    return {
        "at": at,
        "balanceAt": research.time_ms(row.get("balanceAt")),
        "openOrders": research.order_count(row.get("openOrders")),
        "stops": research.order_count(row.get("stops")),
        "holdings": {p["symbol"]: p["net"] for p in positions} if positions is not None else None,
        **{key: research.amount(row, key) for key in research.BALANCES},
    }


def _model_facts(row, at, add):
    model = row.get("model")
    metadata = model if isinstance(model, dict) else {}
    name = research.model_name(model)
    if name:
        add("模型版本", name)
    digest = row.get("modelDigest") or metadata.get("digest")
    if isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest):
        add("模型摘要", digest)
    else:
        add("模型摘要", "未记录")
    add("实验契约摘要", research.digest(row.get("experimentSha256")))
    add("模型清单摘要", research.digest(row.get("manifestSha256")))
    add("权重文件摘要", research.digest(row.get("modelSha256")))
    add("输入摘要", research.digest(row.get("inputSha256")))
    add(
        "输入来源",
        {
            "fixture": "测试夹具",
            "provmo_holdout24": "ProvMO 包内历史样本",
            research.MARKET: "公开成交小时线",
        }.get(row.get("dataSource"), "未记录"),
    )
    if row.get("predictionId"):
        add("预测号", identifier(row["predictionId"]))
    add(
        "预测性质",
        {
            "historical_replay": "历史复算",
            "late": "延迟预测",
            "prospective": "本机提前记录，未经独立见证",
        }.get(demo_a13.prediction_kind(row, at)),
    )
    for key, caption in [
        ("receivedAt", "输入可得时刻"),
        ("generatedAt", "生成时刻"),
        ("referenceAt", "参考价时刻"),
        ("targetStart", "目标期开始"),
        ("targetEnd", "目标期结束"),
    ]:
        t = research.time_ms(row.get(key))
        if t:
            add(caption + "（北京时间）", display_time(t))
    start, end = row.get("inputStart"), row.get("inputEnd")
    if all(type(t) is int and 0 < t < 253402300800000 for t in (start, end)) and start <= end:
        window = " 至 ".join(
            datetime.fromtimestamp(t // 1000, SHANGHAI).strftime("%Y-%m-%d %H:%M")
            for t in (start, end)
        )
        add("输入窗口（北京时间）", window)
    else:
        add("输入窗口", "未记录")
    add("规则版本", research.rule_version(row) or "未记录")
    result = {
        "skip": "跳过",
        "blocked": "未执行",
        "hold": "观望",
        "intent": "形成委托意图",
        "research_only": "历史复算，未发单",
    }.get(row.get("result"))
    add("规则结果", result)


def _slippage(row, price):
    reference = research.amount(row, "referencePx", positive=True)
    bps = research.slippage_bps(row, price)
    if bps is None:
        return "缺少同笔委托参考价或方向，未计算"
    return f"{bps:+.2f} 基点 · 相对 {reference}，正值为不利"


def _label_key(row):
    return tuple(
        row.get(k) for k in ("decisionId", "instId", "targetStart", "targetEnd", "modelDigest")
    )


def _forecast_facts(row, add):
    add("模型摘要", research.digest(row.get("modelDigest")))
    for key, field in (
        ("targetStart", "目标开始"),
        ("targetEnd", "目标结束"),
        ("issuedAt", "签发"),
        ("availableAt", "取得"),
    ):
        if stamp := research.time_ms(row.get(key)):
            add(field + "（北京时间）", display_time(stamp))
    if row.get("mode") in ("native", "extrapolated"):
        add("适用范围", "原生" if row["mode"] == "native" else "实验外推")
    if type(row.get("decisionUp")) is bool:
        add("模型方向", "判涨" if row["decisionUp"] else "判非涨")
    if row.get("probabilityUp") is not None:
        probability = research.forecast_decimal(row, "probabilityUp")
        if not 0 <= probability <= 1:
            raise Rejected("概率记录异常")
        add("上涨概率", f"{probability:.2%}")
    if row.get("expectedReturnBps") is not None:
        add("预期收益（基点）", format(research.forecast_decimal(row, "expectedReturnBps"), "f"))
    for field, name in (("q05Bps", "5%"), ("q50Bps", "50%"), ("q95Bps", "95%")):
        if value := _finite_bps(row.get(field)):
            add(name + " 分位（基点）", value)


def _finite_bps(value):
    if type(value) in (int, float):
        decimal = Decimal(str(value))
        if decimal.is_finite() and abs(decimal) < 10**12:
            return format(decimal, ".6f")
    return None


def _event(key, at, row):
    kind, source = row["kind"], row["source"]
    symbol = check_symbol(row["instId"]) if row.get("instId") else None
    side = SIDES.get(row.get("side"), "")
    facts = []
    event = {"id": key, "at": at, "kind": kind, "source": source, "symbol": symbol, "facts": facts}

    def add(label, value):
        if value is not None:
            facts.append({"label": label, "value": value})

    if row.get("decisionId"):
        if not isinstance(row["decisionId"], str) or not SESSION_ID.fullmatch(row["decisionId"]):
            raise Rejected("决策编号异常")
        add("决策号", row["decisionId"])
        event["decisionId"] = row["decisionId"]
    if kind in ("decision", "fill", "order"):
        if not symbol:
            raise Rejected("委托或成交缺少合约")
        if row.get("clOrdId"):
            add("本机委托号", identifier(row["clOrdId"]))
            event["clientId"] = row["clOrdId"]
        if row.get("ordId"):
            add("平台委托号", identifier(row["ordId"]))
            event["orderId"] = row["ordId"]

    detail = research.reason(row)
    if row.get("edgeBps") is not None:
        if row.get("comparedSymbol"):
            add(
                "同窗换币对照",
                check_symbol(row["comparedSymbol"]) + " · 新币单侧费率上限 5 基点，仅比较",
            )
        else:
            add("比较基准", "反手与续持" if row.get("reviewCode") else "新开一轮与空仓")
        for field, label in (
            ("edgeBps", "预测增益"),
            ("switchCostBps", "预计增量成本含缓冲"),
            ("edgeAfterCostBps", "扣成本后增益"),
            ("futureFeeBps", "未来双边费率"),
            ("spreadCostBps", "价差"),
            ("impactCostBps", "滑点估计"),
            ("bufferBps", "缓冲"),
            ("exitProjectionBps", "退出预测按重入方向折算"),
            ("reentryGainBps", "较退出时改善"),
            ("priorProjectionBps", "前窗同向预期"),
        ):
            if value := research.amount(row, field):
                add(label, f"{Decimal(value):+.3f} 基点")
    if row.get("predictionKind") in ("three_minute", "three_minute_label", "three_minute_gap"):
        origin = "匿名公开行情" if row.get("featureSha256") == research.three.PUBLIC else "模拟行情"
        add(
            "行情来源",
            "离线夹具" if source == "fixture" else "OKX " + origin + " · history-candles · 1m",
        )
    if kind == "risk" and row.get("entryVwap"):
        add("按计划张数估算均价", research.amount(row, "entryVwap"))
        for metric, label in (
            ("entrySlipBps", "单侧保守滑点"),
            ("entryImpactBps", "跨档冲击"),
            ("entryDriftBps", "标记相对预测基准漂移"),
            ("entrySpreadBps", "买卖价差"),
            ("entryFeeBps", "预计单侧费用"),
        ):
            if value := research.amount(row, metric):
                add(label, value + " 基点")
    if row.get("sizeReason") in (
        "budget",
        "exposure",
        "depth",
        "exitDepth",
        "tier",
        "exchange",
        "available",
        "margin",
        "risk",
        "lot",
    ):
        labels = {
            "budget": "目标预算",
            "exposure": "单币或组合名义上限",
            "depth": "入场侧限价内累计深度" if row.get("sizeCaps") else "双向首档深度",
            "exitDepth": "反向保护侧二十基点深度",
            "tier": "风险档位",
            "exchange": "交易所张数上限",
            "available": "可用资金与预留",
            "margin": "保证金限额",
            "risk": "止损与风险预算",
            "lot": "步长取整",
        }
        add("目标张数", research.amount(row, "targetQty"))
        add("计划张数", research.amount(row, "plannedQty"))
        add("定量约束", labels[row["sizeReason"]])
        if isinstance(row.get("sizeCaps"), dict):
            for field, name in labels.items():
                if field != "lot":
                    add(name + "上限（张）", research.amount(row["sizeCaps"], field))
    if (
        kind == "session"
        and "requestedLimit" in row
        and row.get("requestedLimit") == row.get("strategyLimit")
    ):
        add("确认与生效席位", str(research.order_count(row["requestedLimit"])))
    if "strategySha256" in row:
        from autosali.demo_three_strategy import from_fields

        strategy = from_fields(row)
        rule = strategy.rule
        if "strategyProtocol" not in row and rule.version in ("0.4.0", "0.3.0"):
            title = {
                "conservative": "保守对照",
                "balanced": "均衡实验",
                "explore": "探索实验",
                "aggressive": "激进探索",
            }[rule.id]
            add("冻结策略", title + " · " + rule.version.removesuffix(".0"))
        else:
            add("冻结策略", rule.id + " " + rule.version)
        add("本场币种上限", str(strategy.positions))
        if "strategyTakeProfitBps" in row:
            add("策略止盈（基点）", str(strategy.rule.takeProfitBps))
            add("策略止损（基点）", str(strategy.rule.stopLossBps))
        add("策略摘要", strategy.rule.digest)
    if kind == "error" and "faultKind" in row:
        from autosali import demo_fault

        safe = demo_fault.export(row)
        if safe:
            add("阶段", demo_fault.STAGES[safe["faultStage"]])
            add("类别", demo_fault.KINDS[safe["faultKind"]])
            add("接口", demo_fault.ROUTES[safe["faultEndpoint"]])
            add("本机请求号", safe["faultRequestId"])
            add("欧易码", safe.get("faultCode"))
            add("校验码", safe.get("faultCheck"))
            for k, label in zip(
                demo_fault.CLOCK_FIELDS, ("往返毫秒", "时差毫秒", "样本年龄毫秒"), strict=True
            ):
                if k in safe:
                    add(label, str(safe[k]))
            add("校验位置", demo_fault.CHECKS.get(safe.get("faultCheck")))
            add("账单 type", safe.get("faultBillType"))
            add("账单 subType", safe.get("faultBillSubType"))
            if safe.get("faultHTTP"):
                add("HTTP", str(safe["faultHTTP"]))
            for field, title in (
                ("faultFirst", "首次"),
                ("faultLast", "最近"),
                ("faultRecovered", "只读恢复"),
                ("faultRetryAt", "当时计划重试"),
            ):
                if safe.get(field):
                    add(title + "（北京时间）", display_time(safe[field]))
    if kind == "forecast" and row.get("predictionKind") == "fifteen_minute":
        event["kind"] = "risk"
        title = "15 分钟 · 模型预测"
        detail = "原始方向、概率与收益，未确认策略意图或成交。"
        _forecast_facts(row, add)
    elif kind == "forecast" and row.get("predictionKind") == "fifteen_minute_label":
        event["kind"] = "risk"
        title = "15 分钟 · 市场标签"
        _forecast_facts(row, add)
        realized = _finite_bps(row.get("actualBps"))
        end, ready = (
            research.time_ms(row.get("targetEnd")),
            research.time_ms(row.get("availableAt")),
        )
        if not (
            realized
            and end
            and ready
            and end <= ready <= at
            and type(row.get("actualUp")) is bool
            and row["actualUp"] == (row["actualBps"] > 0)
        ):
            detail = "标签时间或方向待核实"
        else:
            detail = ("上涨" if row["actualUp"] else "未上涨") + " · 市场收益 " + realized + " 基点"
    elif kind == "forecast":
        # 原始预测、策略意图、到期标签按同一决策号追踪，均不投影成订单或成交。
        event["kind"] = "risk"
        intent = row.get("intent") or {}
        if row.get("predictionKind") != "strategy_intent" or not isinstance(intent, dict):
            raise Rejected("15 分钟意图记录不完整")
        label = {"enter": "开仓候选", "skip": "跳过", "hold": "续持候选", "exit": "退出候选"}
        action = intent.get("action")
        if (
            action not in label
            or intent.get("symbol") != symbol
            or intent.get("target") != row.get("targetStart")
        ):
            raise Rejected("15 分钟意图与预测不符")
        title = "15 分钟 · " + label[action]
        detail = {
            "tail_risk": "超出策略尾部风险上限",
            "direction_or_cost": "方向、收益或成本条件未满足",
            "accepted": "待执行层复核，实际成交以回执为准",
            "requires_vacancy": "等待空席和原仓退出回执",
        }.get(intent.get("reason"), "详见同笔决策的执行复核")
        _forecast_facts(row, add)
        if row.get("estimatedCostBps") is not None:
            add("估算成本（基点）", format(research.forecast_decimal(row, "estimatedCostBps"), "f"))
        signal = row.get("signalCheck")
        if isinstance(signal, dict):
            basis = {"direction-mean.v1": "模型方向分", "probability-mean.v1": "上涨概率"}.get(
                signal.get("engine")
            )
            add("策略判向依据", basis)
            add("实际判向输入", research.amount(signal, "vote"))
            add("均值门槛（基点）", research.amount(signal, "meanThresholdBps"))
            add("判向后预计扣费差（基点）", research.amount(signal, "meanAfterCostBps"))
    elif kind == "decision":
        event["originAt"] = row.get("signalAt")
        title = (
            "历史复算" if demo_a13.prediction_kind(row, at) == "historical_replay" else "信号判断"
        )
        title += " · " + side if side else ""
        if row.get("probabilityUp") is not None:
            probability = number(str(row["probabilityUp"]))
            if probability > 1:
                raise Rejected("概率记录异常")
            add("模型上涨概率", f"{probability:.2%} · 研究输出")
        add(
            "输入末值" if demo_a13.prediction_kind(row, at) == "historical_replay" else "参考价",
            research.amount(row, "referencePx", positive=True),
        )
        _model_facts(row, at, add)
        detail = detail or "未记录执行原因，请核对委托回执"
    elif kind == "order":
        state = row.get("state")
        title = ORDERS.get(state, "委托状态待核实")
        requested = research.amount(row, "sz", positive=True)
        filled = research.amount(row, "accFillSz")
        if filled is not None:
            value = number(filled)
            if requested and value > Decimal(requested):
                raise Rejected("累计成交量超出委托")
            if state in ("canceled", "mmp_canceled"):
                title = "部分成交，余单撤销" if value else "已撤销，零成交"
        if state in ("partially_filled", "filled") and (
            not filled
            or not requested
            or Decimal(filled) <= 0
            or (state == "filled") != (Decimal(filled) == Decimal(requested))
        ):
            title = "成交数量待核实"
        if (source == "local" or not event.get("orderId")) and state not in (
            "intent",
            "reserved",
            "submitting",
            "unknown",
            "rejected",
        ):
            title = "本机委托记录，回执待核实"
        add("限价", research.amount(row, "px", positive=True))
        add("委托类型", {"ioc": "立即成交并撤销余单", "market": "市价"}.get(row.get("ordType")))
        for field, label in (("createdAt", "委托创建"), ("updatedAt", "回执更新")):
            if t := research.time_ms(row.get(field)):
                add(label + "（北京时间）", display_time(t))
        add("只减仓", {True: "是", False: "否"}.get(row.get("reduceOnly")))
        detail = (
            " · ".join(
                filter(
                    None,
                    (
                        side,
                        f"委托 {requested} 张" if requested else None,
                        f"累计成交 {filled} 张"
                        if filled is not None
                        and source != "local"
                        and state in research.ORDER_REPORTS
                        and event.get("orderId")
                        else None,
                        detail,
                    ),
                )
            )
            or "未取得逐笔成交证据"
        )
    elif kind == "fill":
        size = research.amount(row, "fillSz", positive=True)
        price = research.amount(row, "fillPx", positive=True)
        if (
            source == "local"
            or not size
            or not price
            or not event.get("orderId")
            or not row.get("fillTime")
            or row.get("tradeId") in (None, "", "0")
            or row.get("side") not in ("buy", "sell")
        ):
            raise Rejected("逐笔成交证据不足")
        trade = identifier(row["tradeId"])
        event.update(tradeId=trade, quantity=size, price=price, originAt=row.get("fillTime"))
        title = f"{side}成交"
        detail = f"{size} 张 · 成交价 {price}"
        add("成交号", trade)
        fee = research.amount(row, "fee") if row.get("feeCcy") == "USDT" else None
        pnl = research.amount(row, "fillPnl")
        if pnl is not None and fee is not None:
            net = Decimal(pnl) + Decimal(fee)
            detail += f" · 本笔净额 {net:+.6f} USDT"
            add("本笔净额（不含其他成交和资金费）", f"{net:+.6f} USDT")
        else:
            add("本笔净额", "待核实")
        if row.get("feeCcy") == "USDT" and (rate := research.amount(row, "actualFeeBps")):
            add("实际费率（正为扣费）", f"{Decimal(rate):+.4f} 基点")
        add("手续费与返佣", "待核实" if fee is None else f"{fee} USDT · 负为扣费，正为返佣")
        add("本笔平仓损益", "待核实" if pnl is None else f"{pnl} USDT · 未扣费")
        add("滑点估算", _slippage(row, price))
    elif kind == "account":
        if source == "local":
            raise Rejected("资金来源未核实")
        title = "资金与持仓快照"
        balance = _balance(at, row)
        positions = research.positions(row)
        detail = "权益 " + (balance["equity"] or "—") + " USDT · "
        detail += "持仓待核实" if positions is None else f"持仓 {len(positions)} 个合约"
        add("可用余额（USDT）", balance["available"])
        add("浮动盈亏（USDT）", balance["upl"])
        for field, name in (
            ("realizedPnl", "持仓已实现损益"),
            ("fees", "持仓累计手续费"),
            ("fundingFee", "持仓累计资金费"),
        ):
            add(name, balance[field] + " USDT" if balance[field] is not None else None)
        for field, name in (
            ("netRealized", "本场已实现净额"),
            ("unrealized", "本场未实现"),
            ("sessionNet", "本场账面净额"),
            ("exitEstimate", "估算退出费（5 基点）"),
            ("exitImpactEstimate", "压力价格偏差（20 基点）"),
            ("stressExitNet", "压力退出净额"),
            ("changeAmount", "权益变化"),
            ("netTransfers", "净转入"),
            ("attributionGap", "归因差额"),
        ):
            add(name + "（USDT）", research.amount(row, field))
        if through := research.time_ms(row.get("billsThrough")):
            add("账单截至（北京时间）", display_time(through))
        if issue := row.get("reconciliationIssue"):
            add("净额缺项", research.reason({"reason": issue}))
        for pos in positions or []:
            value = pos.get("currentNet")
            label = f"{Decimal(value):+.6f} USDT" if value else "待核实"
            add(pos["symbol"], f"净持仓 {pos['net']} 张 · 当前仓净盈亏 {label}")
    elif kind == "risk" and (row.get("slotMissed") or row.get("quoteMissing")):
        title = "未能按时预测" if row.get("slotMissed") else "报价缺失，跳过意图"
        for metric, name in (
            ("marketCount", "候选数"),
            ("frozenCount", "冻结数"),
            ("quotedCount", "报价合格数"),
            ("quoteAttempts", "报价刷新次数"),
            ("issueLeftMs", "签发剩余毫秒"),
            ("inferredCount", "推理返回数"),
            ("issueMs", "签发耗时毫秒"),
            ("referenceBlocked", "参考行情受阻数"),
            ("referenceFailures", "参考合约失败数"),
            ("pageFailures", "目标分钟线失败数"),
            ("quoteMissing", "缺报价数"),
        ):
            if type(row.get(metric)) is int:
                add(name, str(row[metric]))
    elif kind == "risk" and row.get("reviewCode"):
        from .. import demo_review

        title = "复评 · 续持原仓" if row["reviewCode"] == "renew" else "复评 · 只减仓退出意图"
        detail = research.reason(row) or demo_review.REASONS.get(
            row["reviewCode"], "复评原因未核实"
        )
        for metric, label in (
            ("firstOpenedAt", "开仓回执"),
            ("reviewedAt", "实际复评"),
            ("nextReviewAt", "下次复评"),
            ("holdQuoteAt", "盘口"),
        ):
            if stamp := research.time_ms(row.get(metric)):
                add(label + "（北京时间）", display_time(stamp))
        for metric, label in (
            ("holdFeeBps", "单侧费率"),
            ("holdSpreadBps", "盘口价差"),
            ("holdSlippageBps", "退出价格偏差估计"),
        ):
            add(label + "（基点）", research.amount(row, metric))
        add("累计续持次数", str(research.order_count(row.get("extensions"))))
        if isinstance(row.get("reviewId"), str) and SESSION_ID.fullmatch(row["reviewId"]):
            add("复评预测号", row["reviewId"])
    elif kind == "risk" and row.get("predictionKind") == "three_minute_gap":
        title = "31 分钟输入未通过"

        add("模型成交量字段", "vol（合约张数）")
        count = research.order_count(row.get("zeroMinutes"))
        if count and count <= 31 and (latest := research.time_ms(row.get("lastZeroAt"))):
            add("零量分钟数", f"{count} / 31")
            add("最近零量分钟起点（北京时间）", display_time(latest))
        detail = research.three.GAPS.get(row.get("gapReason"), detail)
    elif kind == "risk" and row.get("predictionKind") == "three_scan":
        title = "三分钟市场扫描"
        status = row.get("scanStatus")
        if status in research.market.PUBLIC_FILTERS:
            detail = research.market.PUBLIC_FILTERS[status]
            add("已筛除", "、".join(research.check_symbol(s) for s in row["scanSymbols"]))
        for field, label in (
            ("scanTotal", "发现"),
            ("scanEligible", "初筛通过"),
            ("scanPublicExcluded", "公开合约规格筛除"),
            ("scanVisited", "已扫描"),
            ("scanPredicted", "有效预测"),
            ("scanRemaining", "未扫描"),
            ("scanRefused", "风控未通过"),
        ):
            if row.get(field) is not None:
                add(label, str(research.order_count(row[field])))
    elif kind == "risk" and row.get("predictionKind") == "three_minute":
        if row.get("modelDomain"):
            add("模型适用范围", "原域" if row["modelDomain"] == "original" else "未验证外推")
            for k, label in (
                ("shadowLongBps", "影子做多"),
                ("shadowShortBps", "影子做空"),
                ("shadowFlatBps", "空仓"),
                ("estimatedCostBps", "估计成本"),
            ):
                add(label + "（基点）", research.amount(row, k))
        title = "三分钟预测 · " + {"long": "做多", "short": "做空", "flat": "空仓"}[row["side"]]
        add("模型版本", research.model_name(row.get("model")))
        add("模型上涨概率", f"{number(row['probabilityUp']):.2%}")
        add("预计收益（基点）", research.amount(row, "expectedReturnBps"))
        add(
            "对照目标（10 基点）",
            {"long": "做多", "short": "做空", "flat": "空仓"}[row["comparisonSide"]],
        )
        add("目标结束（北京时间）", display_time(row["targetEnd"]))
    elif kind == "risk" and row.get("predictionKind") == "three_minute_label":
        title = "三分钟市场标签"
        add("市场标签", "缺失" if "labelUp" not in row else "上涨" if row["labelUp"] else "未上涨")
    elif kind == "risk" and row.get("predictionKind") == "hourly_shadow":
        title = "即时滚动预测 · 仅观察"
        probability = number(row.get("probabilityUp"))
        if probability > 1:
            raise Rejected("概率记录异常")
        add("未来 24 小时上涨概率", f"{probability:.2%}")
        add("研究资格", "排除训练，不生成委托")
    elif kind == "risk" and row.get("evaluation") is True:
        title = "三分钟评估 · 沿用原预测" if row.get("reused") else "三分钟评估"
        add("标记价格", research.amount(row, "markPx", positive=True))
    elif kind == "session":
        title = "会话 · " + STATES.get(row.get("state"), "待核实")
        detail = detail or "仅记录会话状态"
    else:
        event["kind"] = "risk"
        title = {"error": "运行异常", "protection": "保护核验"}.get(kind, "风险检查")
        detail = detail or "原因待核实"
    if "originAt" in event and event["originAt"] is not None:
        origin = event["originAt"]
        if isinstance(origin, str) and re.fullmatch(r"[0-9]{1,16}", origin):
            origin = int(origin)
        if type(origin) is not int or origin <= 0:
            raise Rejected("事件时间待核实")
        event["originAt"] = origin
    return dict(event, title=title, detail=detail)


# 不改旧库的迁移历史。按主键倒序分段完成来源核验，避免把全部 JSON、来源
# DISTINCT 和排序塞进一次限时语句。旧段同场的污染也必须否决，不能只查最近一页。
_CHUNK = 16_384
_SUMMARY = """
 SELECT payload->>'sessionId' AS sid, payload->>'kind' AS kind, payload->>'source' AS source,
    min(at_ms), max(at_ms), max(id) AS last_id,
    max(id) FILTER (WHERE payload ? 'model') AS model_id,
    bool_and(CASE
      WHEN payload->>'kind'<>'forecast' AND NOT (payload ?| ARRAY['environment','x-simulated-trading','mode','dataSource']) THEN true
      WHEN payload ? 'environment' AND payload->>'environment' IS DISTINCT FROM 'demo' THEN false
      WHEN payload ? 'x-simulated-trading' AND payload->>'x-simulated-trading' IS DISTINCT FROM '1' THEN false
      WHEN payload->>'dataSource'='fixture' AND payload->>'source'<>'fixture' THEN false
      WHEN payload->>'kind'='forecast' THEN coalesce(
          payload->>'horizon_seconds'='900'
          AND length(payload->>'modelDigest')=64
          AND translate(payload->>'modelDigest','abcdef0123456789','')=''
          AND payload->>'instId' ~ '^[A-Z0-9]{1,32}-USDT-SWAP$'
          AND ((payload->>'predictionKind' IN ('fifteen_minute','strategy_intent')
           AND payload->>'mode'=CASE WHEN payload->>'instId'='BTC-USDT-SWAP' THEN 'native' ELSE 'extrapolated' END)
           OR (payload->>'predictionKind'='fifteen_minute_label' AND NOT (payload ? 'mode'))), false)
      ELSE NOT (payload ? 'mode') OR coalesce(payload->>'mode' IN ('demo','okx_demo'),false)
    END) AS allowed, min(id), count(*),
    min(id) FILTER (WHERE %s AND payload->>'kind'='session' AND jsonb_typeof(payload->'startedAt')='number')
 FROM snapshots WHERE category='demo_events' AND id BETWEEN %s AND %s
   AND (%s::text[] IS NULL OR payload->>'sessionId'=ANY(%s::text[]))
 GROUP BY 1,2,3 ORDER BY last_id DESC
"""
_ORIGINS = {
    "fixture": {*KINDS, "error", "protection", "forecast"},
    "local": {"decision", "order", "risk", "error", "session", "protection", "forecast"},
    "okx_demo": {"account", "order", "fill", "protection"},
}


def _sessions(conn, at, *, metadata=None, requested=None, exporting=False, scope=None):
    recent = {}
    end = 2**63 - 1
    while True:
        last_id = conn.execute("SELECT max(id) FROM snapshots WHERE id<=%s", (end,)).fetchone()[0]
        if last_id is None:
            break
        end = last_id - _CHUNK
        # 导出只需核实指定场。列表满后仍查旧段同场污染，其他旧场无需再聚合。
        wanted = [requested] if exporting else scope
        if len(recent) >= SESSIONS:
            wanted = list(recent)
            if requested and requested not in recent:
                wanted.append(requested)
        for sid, kind, source, start, last, key, model, valid, low, count, launched in conn.execute(
            _SUMMARY, (exporting, end + 1, last_id, wanted, wanted)
        ):
            if (
                len(recent) >= SESSIONS
                and sid not in recent
                and (requested is None or sid != requested)
            ):
                continue
            group = recent.setdefault(
                sid,
                {
                    "start": start,
                    "last": last,
                    "low": low,
                    "high": key,
                    "count": 0,
                    "launched": None,
                    "origins": set(),
                    "valid": True,
                    "kinds": {},
                    "model": None,
                },
            )
            group["low"] = min(group["low"], low)
            group["count"] += count
            if launched:
                group["launched"] = min(group["launched"] or launched, launched)
            group["start"] = min(group["start"], start)
            group["last"] = max(group["last"], last)
            group["origins"].add(source)
            group["valid"] &= bool(valid and kind in _ORIGINS.get(source, ()))
            group["kinds"].setdefault(kind, key)
            if kind == "session" and model:
                group["model"] = max(group["model"] or 0, model)
    # 最近 100 场是选择器的容量。明确指定更早的一场时以它替换列表末项。
    if len(recent) > SESSIONS:
        del recent[next(s for s in reversed(recent) if s != requested)]
    references = [
        key for g in recent.values() for key in (g["kinds"].get("session"), g["model"]) if key
    ]
    states = (
        {
            key: (status, model)
            for key, status, model in conn.execute(
                """SELECT id,payload->>'state',CASE
                WHEN payload->>'model'='ProvMO-15M' AND payload ? 'pairVersion'
                THEN to_jsonb('ProvMO ' || (payload->>'pairVersion'))
                ELSE payload->'model' END FROM snapshots
               WHERE category='demo_events' AND id=ANY(%s)""",
                (references,),
            )
        }
        if references
        else {}
    )
    sessions = []
    for sid, group in recent.items():
        sources = group["origins"]
        if (
            not group["valid"]
            or not isinstance(sid, str)
            or not SESSION_ID.fullmatch(sid)
            or not 0 < group["start"] <= group["last"] <= at
            or not (sources == {"fixture"} or sources <= {"okx_demo", "local"})
        ):
            continue
        state = states.get(group["kinds"].get("session"), (None, None))[0]
        model = states.get(group["model"], (None, None))[1]
        sessions.append(
            {
                "id": sid,
                "startedAt": group["start"],
                "lastAt": group["last"],
                "source": "okx_demo" if "okx_demo" in sources else next(iter(sources)),
                "status": STATES.get(state, "待核实"),
                "model": research.model_name(model),
            }
        )
    if recent and not sessions:
        raise Rejected("会话环境、来源或时间待核实")
    if metadata is not None:
        metadata.update(recent)
    return sessions


def _rows(
    conn,
    sid,
    kind,
    before,
    *,
    through=2**63 - 1,
    limit=PAGE,
    decision_id=None,
    first=0,
    timeline=False,
    has_fills=True,
    bounds,
):
    # 受理、累计数量不产生逐笔成交。同一合约成交号重复时只展示首次，跨页规则相同。
    low, high = bounds
    high = min(high, through)
    kinds = [kind] if kind else list(KINDS)
    if "risk" in kinds:
        kinds.extend(("error", "protection", "forecast"))
    cutoff = 2**63 - 1
    if timeline and before != cutoff:
        cursor = conn.execute(
            "SELECT at_ms FROM snapshots WHERE category='demo_events' AND payload->>'sessionId'=%s AND id=%s",
            (sid, before),
        ).fetchone()
        if not cursor:
            raise Rejected("交易时间线游标不属于此会话")
        cutoff = cursor[0]
    rows = conn.execute(
        """WITH trades AS (
             SELECT min(id) AS first_id, count(DISTINCT (
                 payload->>'decisionId',payload->>'clOrdId',payload->>'referencePx',
                 payload->>'ordId',payload->>'side',payload->>'fillTime',payload->>'fillSz',
                 payload->>'fillPx',payload->>'fee',payload->>'feeCcy',payload->>'fillPnl'
             )) AS variants FROM snapshots
             WHERE %s AND category='demo_events' AND payload->>'sessionId'=%s AND payload->>'kind'='fill' AND id BETWEEN %s AND %s
             GROUP BY payload->>'instId',payload->>'tradeId'
        )
        SELECT id,at_ms,payload,variants FROM snapshots LEFT JOIN trades ON id=first_id
        WHERE category='demo_events' AND payload->>'sessionId'=%s
          AND payload->>'kind'=ANY(%s) AND id BETWEEN %s AND %s
          AND (CASE WHEN %s THEN (at_ms,id)<(%s,%s) ELSE id<%s END)
          AND (NOT %s OR payload->>'kind' IN ('decision','order','fill','protection','forecast')
            OR (payload->>'kind'='risk' AND (
               payload->>'decisionId' IS NOT NULL OR payload->>'predictionKind'='hourly_shadow'
               OR payload->>'predictionKind'='three_minute'
               OR NOT (payload ? 'predictionKind')
               OR id IN (SELECT max(id) FROM snapshots
                   WHERE category='demo_events' AND payload->>'sessionId'=%s
                   AND id BETWEEN %s AND %s AND payload->>'predictionKind'='three_scan' GROUP BY payload->>'scanAt'))))
          AND (%s::text IS NULL OR payload->>'decisionId'=%s)
          AND (payload->>'kind' <> 'fill' OR first_id IS NOT NULL)
        ORDER BY CASE WHEN %s THEN at_ms ELSE id END DESC, id DESC LIMIT %s""",
        (
            has_fills and "fill" in kinds,
            sid,
            low,
            high,
            sid,
            kinds,
            max(first, low),
            high,
            timeline,
            cutoff,
            before,
            before,
            timeline,
            sid,
            low,
            high,
            decision_id,
            decision_id,
            timeline,
            limit + 1,
        ),
    ).fetchall()
    if any(variants and variants > 1 for _, _, _, variants in rows):
        raise Rejected("重复成交记录冲突，待核实")
    page = [(key, at, row) for key, at, row, _ in rows[:limit]]
    if timeline or through != 2**63 - 1:
        trade_timeline.link(conn, sid, page, high, low=low)
    return page, len(rows) > limit


def _export(conn, sid, cursor, at, group):
    if not cursor:
        through = group["high"]
        cutoff, before = at, through + 1
    else:
        if set(cursor) != {"through", "before", "at"} or not all(
            type(x) is int for x in cursor.values()
        ):
            raise Rejected("研究导出游标异常")
        through, cutoff, before = cursor["through"], cursor["at"], cursor["before"]
        if not 0 < cutoff <= at or not 0 < before <= through < 2**63 - 1:
            raise Rejected("研究导出范围无效")
    # 同一次验证可能早于点击启动。旧记录没有启动字段时仍可导出整次核查。
    started = group["launched"]
    first = started if started and started <= through else group["low"]
    has_fills = "fill" in group["kinds"]
    rows, more = _rows(
        conn,
        sid,
        None,
        before,
        through=through,
        limit=research.EXPORT_PAGE,
        first=first,
        bounds=(group["low"], group["high"]),
        has_fills=has_fills,
    )
    # 所有金额、标识与回执先通过界面共用的核对，再按研究白名单投影。
    for item in rows:
        _event(*item)
    result = research.export_page(conn, rows, through, cutoff, more)
    if not cursor and not has_fills and first == group["low"]:
        result["recordedCount"] = group["count"]
    elif not cursor:
        # 单场按 _rows 的成交去重口径冻结总数，额外派生的 24h 标签不占原记录。
        result["recordedCount"] = conn.execute(
            """SELECT count(*) FILTER (WHERE first_id >= %s) FROM (
                   SELECT min(id) AS first_id FROM snapshots
                   WHERE category='demo_events' AND payload->>'sessionId'=%s
                     AND id BETWEEN %s AND %s AND payload->>'kind'='fill'
                   GROUP BY payload->>'instId',payload->>'tradeId'
                   UNION ALL
                   SELECT id FROM snapshots WHERE category='demo_events'
                     AND payload->>'sessionId'=%s AND id BETWEEN %s AND %s
                     AND payload->>'kind'<>'fill'
               ) AS original""",
            (first, sid, group["low"], through, sid, first, through),
        ).fetchone()[0]
    return result


def observe(conn, req: dict, *, clock=None) -> dict:
    """只响应 demoObserve。筛选只作用于时间线，概览和资金图始终来自选中会话。"""
    scope = req.get("modelScope")
    if "modelScope" in req:
        if not isinstance(scope, str) or not re.fullmatch(
            r"ProvMO [0-9]{1,6}(?:\.[0-9]{1,6}){2}", scope
        ):
            raise Rejected("模型版本无效")
        req = {k: v for k, v in req.items() if k != "modelScope"}
    timeline = req.get("timeline", False)
    sid, kind, trace = req.get("sessionId"), req.get("kind"), req.get("decisionId")
    before = req.get("before", 2**63 - 1)
    daily = set(req) == {"op", "dayStart", "export"}
    if (
        (
            not daily
            and set(req) - {"op", "sessionId", "kind", "before", "decisionId", "export", "timeline"}
        )
        or ("timeline" in req and (timeline is not True or kind is not None or "export" in req))
        or req.get("op") != "demoObserve"
        or ("sessionId" in req and (not isinstance(sid, str) or not SESSION_ID.fullmatch(sid)))
        or ("kind" in req and kind not in KINDS)
        or type(before) is not int
        or not 0 < before < 2**63
        or ("before" in req and not sid)
        or (
            "decisionId" in req
            and (not sid or not isinstance(trace, str) or not SESSION_ID.fullmatch(trace))
        )
        or (
            "export" in req
            and (
                (not daily and set(req) != {"op", "sessionId", "export"})
                or not isinstance(req["export"], dict)
            )
        )
    ):
        raise Rejected("模拟盘观察查询无效")
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        conn.execute("SET LOCAL statement_timeout='1500ms'")
        at = (clock or now_ms)()
        # 按会话筛选，保留同一场的全部回执和来源检查。不能从 15 分钟周期推断版本。
        ids = None
        if scope:
            ids = [
                row[0]
                for row in conn.execute(
                    """SELECT payload->>'sessionId' FROM snapshots
                       WHERE category='demo_events' AND payload->>'kind'='session'
                         AND payload->>'model' IS NOT NULL
                       GROUP BY 1
                       HAVING bool_and(payload->>'source' IS NOT DISTINCT FROM 'local'
                           AND CASE WHEN payload->>'model'='ProvMO-15M'
                               THEN 'ProvMO ' || (payload->>'pairVersion')
                               ELSE payload->>'model' END IS NOT DISTINCT FROM %s
                           AND payload->>'horizon_seconds' IS NOT DISTINCT FROM '900')
                         AND bool_and(coalesce(payload->>'modelDigest','') ~ '^[a-f0-9]{64}$')
                         AND count(DISTINCT payload->>'modelDigest')=1""",
                    (scope,),
                )
            ]
            if sid and sid not in ids:
                raise Rejected("会话与所选模型不符")
        metadata = {}
        sessions = (
            []
            if daily or ids == []
            else _sessions(
                conn, at, metadata=metadata, requested=sid, exporting="export" in req, scope=ids
            )
        )
        result = {
            "schema": 1,
            "mode": "demo",
            "at": at,
            "sessions": sessions,
            "quarantinedSessions": len(metadata) - len(sessions),
            "sessionId": None,
            "curve": [],
            "positions": None,
            "positionsAt": None,
            "decision": None,
            "events": [],
            "more": False,
        }
        if daily:
            from .demo_day import export_day

            result["export"] = export_day(
                conn, req["dayStart"], req["export"], at, _event, SESSION_ID, scope=ids
            )
            return result
        if sid is None:
            if not sessions:
                return result
            sid = sessions[0]["id"]
            if sid != next(iter(metadata)):
                # “最新”不能在来源异常时悄悄切成上一场。仍可按编号直接查已核实的场次。
                raise Rejected("最新会话环境、来源或时间待核实，已隔离")
        if not any(s["id"] == sid for s in sessions):
            if sid in metadata:
                raise Rejected("此会话环境、来源或时间待核实，已隔离")
            raise Rejected("本机未找到此模拟会话")
        result["sessionId"] = sid
        group = metadata[sid]
        bounds = (group["low"], group["high"])
        if "export" in req:
            result["export"] = _export(conn, sid, req["export"], at, group)
            return result
        latest_ids = metadata[sid]["kinds"]
        decision = (
            conn.execute(
                """SELECT id, at_ms, payload FROM snapshots WHERE category='demo_events'
                   AND payload->>'sessionId'=%s AND id=%s""",
                (sid, latest_ids["decision"]),
            ).fetchone()
            if "decision" in latest_ids
            else None
        )
        labels = {}
        current_labels = {}

        def display(key, recorded, row):
            event = _event(key, recorded, row)
            if row.get("predictionKind") in ("fifteen_minute", "strategy_intent"):
                end = research.time_ms(row.get("targetEnd"))
                value = current_labels.get(_label_key(row))
                if not value:
                    if end and at < end:
                        value = "目标期尚未结束"
                    elif trace and not result["more"] and "before" not in req and end:
                        value = "已到期，尚无匹配的封存标签"
                    else:
                        value = "按决策号追踪到期标签"
                event["facts"].append({"label": "市场标签", "value": value})
            if row["kind"] != "decision":
                return event
            reference = tuple(
                row.get(k) for k in ("instId", "dataSource", "signalAt", "targetStart", "targetEnd")
            )
            if reference not in labels:
                labels[reference] = research.market_label(conn, row, at)
            status, label = labels[reference]
            value = {
                "unknown": "目标期未记录或输入来源待核实",
                "pending": "目标期尚未结束",
                "missing": "已到期，缺少完整公开小时线",
            }.get(status)
            if label:
                origin = "测试夹具" if label["source"] == "fixture" else "公开成交小时线"
                direction = "上涨" if label["labelUp"] else "未上涨"
                value = f"{origin} · {direction} · {label['targetOpen']} → {label['targetClose']}"
            event["facts"].append({"label": "市场标签", "value": value})
            if label:
                event["facts"].append(
                    {"label": "行情收齐（北京时间）", "value": display_time(label["availableAt"])}
                )
                event["facts"].append(
                    {"label": "24 小时行情摘要", "value": label["publicBarsSha256"]}
                )
            return event

        if decision:
            result["decision"] = display(*decision)
        samples = (
            conn.execute(
                """SELECT DISTINCT ON (at_ms) at_ms, payload FROM snapshots
               WHERE category='demo_events' AND payload->>'sessionId'=%s AND payload->>'kind'='account'
               AND id BETWEEN %s AND %s ORDER BY at_ms DESC,id DESC LIMIT %s""",
                (sid, *bounds, SAMPLES),
            ).fetchall()
            if "account" in latest_ids
            else []
        )
        if samples:
            if any(row["source"] == "local" for _, row in samples):
                raise Rejected("资金快照来源待核实")
            result["curve"] = [_balance(t, row) for t, row in reversed(samples)]
            t, latest = samples[0]
            result["positions"] = research.positions(latest, observed=True)
            if "symbolTotals" in latest:
                result["symbolTotals"] = research.totals(latest, observed=True)
            if timeline and result["positions"] is not None:
                book = latest.get("portfolio") or {}
                if book.get("verified") is True and type(book.get("limit")) is int:
                    limit = book["limit"]
                    legs = book.get("items", [])
                    symbols = {check_symbol(item["instId"]) for item in legs}
                    held = {item["symbol"] for item in result["positions"]}
                    allowed = (
                        demo_three_strategy.from_fields(latest).positions
                        if "strategySha256" in latest
                        else latest["intentLimit"]
                        if latest.get("horizon_seconds") == 900
                        and type(latest.get("intentLimit")) is int
                        and 1 <= latest["intentLimit"] <= 5
                        else 3
                    )
                    if held <= symbols and len(symbols) == len(legs) <= limit == allowed:
                        result.update(positionLimit=limit, occupiedSlots=len(symbols))
            if result["positions"] is not None:
                result["positionsAt"] = t
        if timeline:
            visible = {"risk", "decision", "order", "fill", "protection", "forecast"}
        elif kind == "risk":
            visible = {"risk", "error", "protection", "forecast"}
        else:
            visible = {kind} if kind else set(latest_ids)
        if not (visible & latest_ids.keys()) and not (timeline and "before" in req):
            return result
        rows, result["more"] = _rows(
            conn,
            sid,
            kind,
            before,
            decision_id=trace,
            timeline=timeline,
            has_fills="fill" in latest_ids,
            bounds=bounds,
        )
        for item in rows:
            if item[2].get("predictionKind") == "fifteen_minute_label":
                key = _label_key(item[2])
                value = _event(*item)["detail"]
                if current_labels.setdefault(key, value) != value:
                    current_labels[key] = "同一决策的市场标签冲突，待核实"
        if timeline:
            trade_timeline.groups(conn, sid, rows, bounds)
            result["events"] = [
                trade_timeline.describe(display(*item), item[2], display_time) for item in rows
            ]
        else:
            result["events"] = [display(*item) for item in rows]
        return result
