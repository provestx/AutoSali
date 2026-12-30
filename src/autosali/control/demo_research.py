"""面向本机研究的结构化白名单。不能读取账户恢复点、调用交易所或接收文件路径。"""

import hashlib
import json
import re
from decimal import Decimal, localcontext

from autosali import demo_results as results
from autosali import demo_scan as market
from autosali import demo_three as three
from autosali import demo_three_strategy as exploration
from autosali.market import DAY, HOUR
from autosali.okx.entry_checks import unsent
from autosali.okx.wire import Rejected, check_symbol, number, objects
from autosali.updates import unified

from . import demo_a13

SCHEMA = "autosali.provmo.v1"
EXPORT_PAGE = 120
BALANCES = ("equity", "available", "upl", "realizedPnl", "fees", "fundingFee")
ORDER_REPORTS = ("live", "partially_filled", "filled", "canceled", "mmp_canceled")
MARKET = "okx_public_history_candles_1H"


def amount(row, key, *, positive=False):
    value = row.get(key)
    if value in (None, ""):
        return None
    return format(number(value, positive=positive, signed=True), "f")


def reason(row):
    # 原始异常、凭证字段和自由格式的英文消息均不转发。只允许简短中文运行说明。
    reason = row.get("reason")
    if not reason:
        return None
    if (
        isinstance(reason, str)
        and re.fullmatch(
            r"[\u4e00-\u9fff0-9 ，。、：；（）·%+./-]{1,120}",
            re.sub(r"ProvMO|USDT|OKX|IOC|ATR|API|BTC|UTC|K", "", reason),
        )
        and re.search(r"[\u4e00-\u9fff]", reason)
        and not re.search(
            r"[0-9]{7}|密钥|凭证|口令|密码|令牌|账号|账户编号|账户名称|用户名|邮箱|手机号", reason
        )
    ):
        return reason
    return "原因已隐藏，请核对会话状态"


def totals(row, *, observed=False):
    fields = (*results.TOTALS, *results.ESTIMATES, "unrealized") if observed else results.TOTALS
    return [
        {"symbol": check_symbol(x["symbol"]), **{key: amount(x, key) for key in fields}}
        for x in objects(row["symbolTotals"])
    ]


def positions(row, *, observed=False):
    fields = (
        (*results.MONEY, "exitImpactEstimate", "stressExitNet", "unrealized")
        if observed
        else results.MONEY
    )
    if row.get("positions") is None:
        return None
    positions = {}
    for item in objects(row["positions"]):
        symbol = check_symbol(item.get("instId"))
        net = number(item.get("pos"), signed=True)
        if not net:
            continue
        if symbol in positions:
            raise Rejected("同一合约持仓重复，待核实")
        positions[symbol] = {
            "symbol": symbol,
            "net": format(net, "f"),
            "average": amount(item, "avgPx", positive=True),
            "mark": amount(item, "markPx", positive=True),
            "upl": amount(item, "upl"),
            "realizedPnl": amount(item, "realizedPnl"),
            "fee": amount(item, "fee"),
            "fundingFee": amount(item, "fundingFee"),
            **{k: amount(item, k) for k in fields if k in item},
            "updatedAt": time_ms(item.get("uTime")),
        }
    return list(positions.values())


def model_name(model):
    if model == three.MODEL:
        return model
    if model in ("fixture", "测试夹具"):
        return "测试夹具"
    if isinstance(model, dict):
        model = model.get("version")
    if isinstance(model, str) and re.fullmatch(
        r"(?:ProvMO[ -]?)?[0-9]{1,3}(?:\.[0-9]{1,3}){1,2}", model
    ):
        return model
    return None


def time_ms(value):
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,14}", value):
        value = int(value)
    return value if type(value) is int and 0 < value < 253402300800000 else None


def digest(value):
    return value if isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) else None


def rule_version(row):
    rule = row.get("ruleVersion")
    if rule in exploration.NAMES.values():
        return rule
    if isinstance(rule, str) and re.fullmatch(
        r"(?:v|ProvMO[ -]?)?[0-9]{1,3}(?:\.[0-9]{1,3}){0,3}", rule
    ):
        return rule
    return None


def _inputs(row):
    closes = row.get("inputCloses")
    if closes is None:
        return None
    target = time_ms(row.get("signalAt"))
    if not (
        target
        and row.get("inputStart") == target - 26 * HOUR
        and row.get("inputEnd") == target - 2 * HOUR
        and isinstance(closes, list)
        and len(closes) == 25
        and all(number(x, positive=True) for x in closes)
        and hashlib.sha256(json.dumps(closes, separators=(",", ":")).encode()).hexdigest()
        == row.get("inputSha256")
    ):
        raise Rejected("研究输入窗口或摘要待核实")
    return closes


def slippage_bps(row, price):
    reference = amount(row, "referencePx", positive=True)
    if not reference or not price or row.get("side") not in ("buy", "sell"):
        return None
    with localcontext() as ctx:
        ctx.prec = 80
        change = (Decimal(price) - Decimal(reference)) / Decimal(reference)
        return change * (10000 if row["side"] == "buy" else -10000)


def market_label(conn, row, cutoff):
    """目标期左闭右开。已收满整日且全部小时线在查询截止前确认，才产生独立行情标签。"""
    start, end = time_ms(row.get("targetStart")), time_ms(row.get("targetEnd"))
    if row.get("source") != "fixture" and row.get("dataSource") not in ("provmo_holdout24", MARKET):
        return "unknown", None
    if not start or start % DAY or end != start + DAY or start != time_ms(row.get("signalAt")):
        return "unknown", None
    if cutoff < end:
        return "pending", None
    bars = conn.execute(
        """SELECT start_ms, o, h, l, c, quote_volume, received_ms FROM bars
           WHERE symbol=%s AND kind='trade' AND confirmed AND quote_volume>0 AND interval_ms=%s
           AND start_ms>=%s AND start_ms<%s AND received_ms>=start_ms+interval_ms
           AND received_ms<=%s ORDER BY start_ms""",
        (check_symbol(row.get("instId")), HOUR, start, end, cutoff),
    ).fetchall()
    if [b[0] for b in bars] != list(range(start, end, HOUR)):
        return "missing", None
    open_price, close_price = bars[0][1], bars[-1][4]
    if not all(x.is_finite() and x > 0 for b in bars for x in b[1:-1]):
        return "missing", None
    evidence = [[b[0], *(format(x, "f") for x in b[1:-1]), b[-1]] for b in bars]
    raw = json.dumps(
        evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )
    return "mature", {
        "kind": "market_label",
        "source": "fixture" if row["source"] == "fixture" else MARKET,
        "targetStart": start,
        "targetEnd": end,
        "availableAt": max(b[-1] for b in bars),
        "hours": len(evidence),
        "publicBarsSha256": hashlib.sha256(raw.encode("ascii")).hexdigest(),
        "targetOpen": format(open_price, "f"),
        "targetClose": format(close_price, "f"),
        "labelUp": close_price > open_price,
    }


def stable_id(role, *values):
    """不同角色使用独立命名空间。绝不以 UID、凭据、账户散列或其他身份字段参与计算。"""
    if any(x in (None, "") for x in values):
        return None
    return hashlib.sha256(
        json.dumps([SCHEMA, role, *values], separators=(",", ":")).encode()
    ).hexdigest()


def order_count(value):
    return value if type(value) is int and 0 <= value <= 100000 else None


def _three(row, event, at, cutoff):
    symbol = event.get("instId") or check_symbol(row["instId"])
    kind = row["predictionKind"]
    public = row.get("featureSha256") == three.PUBLIC
    market_source = (
        "fixture"
        if row["source"] == "fixture"
        else (three.PUBLIC_SOURCE if public else "okx_public_history_candles_1m")
    )
    contract = row.get("experimentSha256", exploration.OLD_CONTRACT)
    modern = contract in (exploration.V2_CONTRACT, exploration.CONTRACT, *exploration.CATALOGS)
    if (
        (not modern and (contract != exploration.OLD_CONTRACT or symbol not in three.SYMBOLS))
        or row.get("dataSource") != market_source
        or any(row.get(k) != v for k, v in three.IDENTITY.items())
        or row.get("modelExecutionEnabled") is not False
        or row.get("trainingEligible") is not False
    ):
        raise Rejected("三分钟记录来源不符")
    event.update(
        **three.IDENTITY,
        instId=symbol,
        predictionKind=kind,
        trainingEligible=False,
        modelExecutionEnabled=False,
        dataSource=market_source,
        marketEnvironment="fixture"
        if row["source"] == "fixture"
        else ("okx_public" if public else "okx_demo"),
        volumeField="vol",
        costBps=three.COST,
        barMs=three.BAR,
        horizonMs=three.STEP,
        cadenceMs=three.STEP,
        ruleVersion={
            exploration.OLD_CONTRACT: exploration.OLD_RULE,
            exploration.V2_CONTRACT: exploration.V2_RULE,
            exploration.CONTRACT: exploration.RULE,
            exploration.CATALOG: exploration.CATALOG_RULE,
            exploration.MULTI: exploration.MULTI_RULE,
            exploration.FIVE: exploration.FIVE_RULE,
            exploration.EXITS: exploration.EXIT_RULE,
            exploration.PARAMETERS: exploration.PARAMETER_RULE,
        }[contract],
        experimentSha256=contract,
        modelDomain=market.domain(symbol),
        forecastKeySha256=digest(row.get("forecastKeySha256")),
        **{
            k: time_ms(row.get(k))
            for k in (
                "assessedAt",
                "nextAt",
                "inputStart",
                "inputEndExclusive",
                "receivedAt",
                "generatedAt",
                "targetStart",
                "targetEnd",
            )
        },
    )
    if modern:
        event["scanAt"] = time_ms(row.get("scanAt"))
        if not event["scanAt"] or event["scanAt"] > at:
            raise Rejected("扫描时钟异常")
        if kind != "three_minute_gap":
            spread = number(row["spreadBps"])
            if spread > 10:
                raise Rejected("价差异常")
            event["spreadBps"] = format(spread, "f")
    if kind == "three_minute_gap":
        event.update(labelStatus="no_prediction", result="skip")
        if row.get("gapReason") in three.GAPS:
            event["gapReason"] = row["gapReason"]
            if row["gapReason"] == "zero_volume" and "zeroMinutes" in row:
                count = order_count(row.get("zeroMinutes"))
                latest = time_ms(row.get("lastZeroAt"))
                anchor = event["assessedAt"] // three.BAR * three.BAR
                if (
                    not count
                    or count > three.COUNT
                    or not latest
                    or latest % three.BAR
                    or not anchor - three.COUNT * three.BAR <= latest < anchor
                ):
                    raise Rejected("零量分钟记录异常")
                event.update(zeroMinutes=count, lastZeroAt=latest)
        return
    t = event["targetStart"]
    end = event["targetEnd"]
    if not t or t % three.BAR or end != t + three.STEP or not t <= event["receivedAt"] <= at:
        raise Rejected("三分钟时钟异常")
    event.update(referencePx=amount(row, "referencePx", positive=True))
    if kind == "three_minute_label":
        if event["receivedAt"] < end:
            raise Rejected("标签提前")
        price = amount(row, "targetClose", positive=True)
        if modern and price:
            realized = (number(price) / number(event["referencePx"], positive=True) - 1) * 10000
            event.update(
                marketReturnBps=format(realized, ".10f"), **market.shadows(realized, spread, True)
            )
        event.update(
            targetClose=price,
            labelStatus="mature" if price else "missing",
            labelUp=number(price) > number(event["referencePx"]) if price else None,
            availableAt=event["receivedAt"],
        )
        return
    c, v = row["inputCloses"], row["inputVolumes"]
    if (
        not event["inputStart"] == t - three.COUNT * three.BAR
        or event["inputEndExclusive"] != t
        or not event["receivedAt"] <= event["generatedAt"] <= at
        or event["generatedAt"] >= t + three.BAR
        or len(c) != three.COUNT
        or len(v) != three.COUNT
        or not all(number(x, positive=True) for x in c + v)
        or row["inputSha256"] != three.window_digest(symbol, t, c, v)
        or row["experimentSha256"] != contract
    ):
        raise Rejected("三分钟输入或用途未核实")
    p = number(row["probabilityUp"])
    r = number(row["expectedReturnBps"], signed=True)
    if modern:
        event.update(quoteAt=time_ms(row.get("quoteAt")), **market.shadows(r, spread))
    event.update(
        inputCloses=c,
        inputVolumes=v,
        inputSha256=digest(row["inputSha256"]),
        probabilityUp=amount(row, "probabilityUp"),
        expectedReturnBps=amount(row, "expectedReturnBps"),
        side=exploration.from_fields(row).compare(p, r)[0]
        if contract in exploration.CATALOGS
        else exploration.direction(p, r),
        comparisonSide=exploration.direction(p, r, comparison=True),
        labelStatus="pending" if cutoff < end else "missing",
    )


def record(conn, key, at, row, cutoff, through=None):
    kind = row["kind"]
    symbol = check_symbol(row.get("instId")) if row.get("instId") else None
    event = {
        "schema": SCHEMA,
        "kind": kind,
        "source": row["source"],
        "recordedAt": at,
        "sessionId": stable_id("session", row["sessionId"]),
        "eventId": stable_id("event", row["sessionId"], key),
    }
    from .. import demo_review
    from ..demo_experiment_risk import SIZE_REASONS, TARGETS

    if "featureSha256" in row:
        if row["featureSha256"] != three.PUBLIC:
            raise Rejected("行情来源未核实")
        event["featureSha256"] = three.PUBLIC
        for field in ("faceValue", "featureTick", "featureLot", "demoTick", "demoLot"):
            if row.get(field) is not None:
                event[field] = amount(row, field, positive=True)
    if "reviewSha256" in row:
        if row["reviewSha256"] not in exploration.REVIEWS:
            raise Rejected("续持契约异常")
        event["reviewSha256"] = row["reviewSha256"]
        if row["reviewSha256"] in exploration.COST_POLICIES and kind == "risk":
            for field in (*demo_review.COST_FIELDS, *demo_review.REENTRY_FIELDS):
                if field in row:
                    event[field] = amount(row, field)
            if row.get("costSkipped") is True:
                event["costSkipped"] = True
            if "weakWindows" in row:
                event["weakWindows"] = order_count(row["weakWindows"])
            if "comparedSymbol" in row:
                event["comparedSymbol"] = check_symbol(row["comparedSymbol"])
    if "reviewCode" in row:
        count = order_count(row.get("extensions"))
        if (
            kind != "risk"
            or not event.get("reviewSha256")
            or row["reviewCode"] not in demo_review.REASONS
            or count is None
            or count > demo_review.MAX_EXTENSIONS
        ):
            raise Rejected("续持记录未核实")
        event.update(
            instId=symbol,
            reviewCode=row["reviewCode"],
            extensions=count,
            reviewId=stable_id("decision", row.get("reviewId")),
            **{
                k: time_ms(row.get(k))
                for k in (
                    "firstOpenedAt",
                    "previousExitAt",
                    "nextReviewAt",
                    "reviewedAt",
                    "holdQuoteAt",
                )
            },
            **{k: amount(row, k) for k in ("holdFeeBps", "holdSpreadBps", "holdSlippageBps")},
        )

    target = row.get("notionalPercent")
    if row.get("fullBudget") is True:
        if type(target) is not int or target != 0 or row.get("sizingSha256") != exploration.CASH:
            raise Rejected("满仓预算标识异常")
        event.update(fullBudget=True, sizingSha256=exploration.CASH)
    if type(target) is int and target in TARGETS:
        event["notionalPercent"] = target
        if target:
            if row.get("sizingSha256") != exploration.SIZING:
                raise Rejected("名义预算契约异常")
            event["sizingSha256"] = exploration.SIZING
    if kind == "risk" and row.get("sizeReason") in SIZE_REASONS:
        event.update(
            sizeReason=row["sizeReason"],
            targetQty=amount(row, "targetQty"),
            plannedQty=amount(row, "plannedQty"),
        )
        if "sizeCaps" in row:
            event["sizeCaps"] = {k: amount(row["sizeCaps"], k) for k in SIZE_REASONS if k != "lot"}
    if "strategySha256" in row:
        event.update(exploration.frozen_fields(exploration.from_fields(row)))
        if kind == "session" and "requestedLimit" in row:
            if order_count(row["requestedLimit"]) != event["strategyLimit"]:
                raise Rejected("场次上限与授权不符")
            event["requestedLimit"] = row["requestedLimit"]
    if kind in ("decision", "order", "fill"):
        event.update(
            a13Issues=demo_a13.issues(row),
            instId=symbol,
            decisionId=stable_id("decision", row.get("decisionId")),
            clOrdId=stable_id("client", row.get("clOrdId")),
            side=row.get("side")
            if row.get("side") in ("buy", "sell", "hold", "long", "short")
            else None,
            referencePx=amount(row, "referencePx", positive=True),
        )
    if kind == "risk" and row.get("positionDecision") == "hold":
        event["positionDecision"] = "hold"
    if kind == "risk" and row.get("decisionId"):
        event["decisionId"] = stable_id("decision", row["decisionId"])
    if kind in ("order", "fill"):
        from .trade_timeline import action

        event["ordId"] = stable_id("order", symbol, row.get("ordId"))
        event["tradeAction"] = action(row)[0]
        if kind == "order":
            event["submittedAt"] = time_ms(row.get("submittedAt"))
            if check := unsent(row):
                event["entryCheck"] = check
        elif type(row.get("reduceOnly")) is bool:
            event["reduceOnly"] = row["reduceOnly"]
    if row.get("unifiedBuild") == unified.BUILD and row.get("unifiedSha256") == unified.PACKAGE:
        event.update(unifiedBuild=unified.BUILD, unifiedSha256=unified.PACKAGE)
    if kind == "error":
        from autosali import demo_fault

        event.update(demo_fault.export(row))
        if symbol:
            event["instId"] = symbol
    if kind in ("session", "risk", "error", "decision", "order"):
        event["reason"] = reason(row)
    if kind == "risk" and row.get("scanAt"):
        event.update(scanAt=time_ms(row.get("scanAt")), instId=symbol)
    if kind == "risk" and row.get("predictionKind") == "three_scan":
        status = row["scanStatus"]
        names = row.get("scanSymbols", [])
        if (
            row["experimentSha256"]
            not in (exploration.V2_CONTRACT, exploration.CONTRACT, *exploration.CATALOGS)
            or status not in market.STATUSES
            or not isinstance(names, list)
            or len(names) > 32
        ):
            raise Rejected("扫描记录异常")
        event.update(
            predictionKind="three_scan",
            scanStatus=status,
            scanDone=time_ms(row.get("scanDone")),
            experimentSha256=row["experimentSha256"],
            trainingEligible=False,
            dataSource="fixture"
            if row["source"] == "fixture"
            else "okx_demo_instruments_public_tickers",
            scanSymbols=[check_symbol(s) for s in names],
            **{
                k: order_count(row.get(k))
                for k in (
                    "scanTotal",
                    "scanUnsupported",
                    "scanPublicExcluded",
                    "scanEligible",
                    "scanVisited",
                    "scanPredicted",
                    "scanRemaining",
                    "scanReused",
                    "scanRefused",
                    "scanQuoteExcluded",
                )
            },
        )
    if kind == "risk" and row.get("predictionKind") in (
        "three_minute",
        "three_minute_label",
        "three_minute_gap",
    ):
        _three(row, event, at, cutoff)
        if row["predictionKind"] == "three_minute" and cutoff >= row["targetEnd"]:
            label = conn.execute(
                """SELECT payload FROM snapshots WHERE category='demo_events'
            AND payload->>'sessionId'=%s AND payload->>'predictionKind'='three_minute_label'
            AND payload->>'forecastKeySha256'=%s AND at_ms BETWEEN %s AND %s AND id<=%s ORDER BY id LIMIT 1""",
                (
                    row["sessionId"],
                    row["forecastKeySha256"],
                    end_at := row["targetEnd"],
                    min(cutoff, end_at + 32 * three.BAR),
                    through or 2**63 - 1,
                ),
            ).fetchone()
            if label:
                result = {}
                _three(label[0], result, cutoff, cutoff)
                if (
                    result["targetStart"] != event["targetStart"]
                    or result["instId"] != symbol
                    or result["dataSource"] != event["dataSource"]
                    or result["experimentSha256"] != event["experimentSha256"]
                    or label[0].get("strategySha256") != event.get("strategySha256")
                    or label[0].get("strategyLimit") != event.get("strategyLimit")
                    or result.get("spreadBps") != event.get("spreadBps")
                    or result["targetClose"]
                    and result["referencePx"] != event["referencePx"]
                ):
                    raise Rejected("到期标签合约不符")
                event.update(
                    {
                        k: result[k]
                        for k in (
                            "targetClose",
                            "labelStatus",
                            "labelUp",
                            "availableAt",
                            "marketReturnBps",
                            "matureLongBps",
                            "matureShortBps",
                            "matureFlatBps",
                        )
                        if k in result
                    }
                )
    if kind == "risk" and (
        row.get("evaluation") is True or row.get("predictionKind") == "hourly_shadow"
    ):
        # 与日频 decision 分离，绝不补市场标签，也不接受任意额外模型字段。
        shadow = row.get("predictionKind") == "hourly_shadow"
        event.update(
            instId=symbol,
            model=model_name(row.get("model")),
            predictionKind="hourly_shadow" if shadow else "evaluation",
            trainingEligible=False,
            labelStatus="excluded",
            result="skip" if shadow else "evaluation",
            forecastKeySha256=digest(row.get("forecastKeySha256")),
            **{
                k: time_ms(row.get(k))
                for k in ("generatedAt", "inputEndExclusive", "targetStart", "targetEnd")
            },
        )
        if shadow:
            event.update(
                inputCloses=_inputs(row),
                probabilityUp=amount(row, "probabilityUp"),
                dataSource=row.get("dataSource")
                if row.get("dataSource") in ("fixture", MARKET)
                else None,
                referencePx=amount(row, "referencePx", positive=True),
                **{k: time_ms(row.get(k)) for k in ("receivedAt", "inputStart", "inputEnd")},
                **{
                    k: digest(row.get(k))
                    for k in (
                        "modelDigest",
                        "modelSha256",
                        "manifestSha256",
                        "inputSha256",
                        "requestSha256",
                    )
                },
            )
        else:
            event.update(
                **{
                    k: time_ms(row.get(k))
                    for k in ("assessedAt", "nextAt", "markAt", "barMs", "horizonMs", "cadenceMs")
                },
                markPx=amount(row, "markPx", positive=True),
                reused=row.get("reused") is True,
            )
    if kind == "decision":
        status, label = market_label(conn, row, cutoff)
        value = row.get("probabilityUp")
        event.update(
            inputEndExclusive=demo_a13.window_end(row),
            predictionId=stable_id("prediction", row.get("predictionId")),
            receivedAt=time_ms(row.get("receivedAt")),
            **{
                k: digest(row.get(k))
                for k in (
                    "experimentSha256",
                    "forecastKeySha256",
                    "requestSha256",
                    "recordSha256",
                    "readerSha256",
                    "manifestSha256",
                )
            },
            model=model_name(row.get("model")),
            ruleVersion=rule_version(row),
            inputCloses=_inputs(row),
            dataSource=row.get("dataSource")
            if row.get("dataSource") in ("fixture", "provmo_holdout24", MARKET)
            else None,
            referenceAt=time_ms(row.get("referenceAt")),
            predictionKind=demo_a13.prediction_kind(row, at),
            labelStatus=status,
            probabilityUp=format(number(str(value)), "f") if value is not None else None,
            result=row.get("result")
            if row.get("result") in ("skip", "research_only", "hold", "blocked", "intent")
            else None,
            **{k: digest(row.get(k)) for k in ("inputSha256", "modelDigest", "modelSha256")},
            **{
                k: time_ms(row.get(k))
                for k in (
                    "signalAt",
                    "generatedAt",
                    "inputStart",
                    "inputEnd",
                    "targetStart",
                    "targetEnd",
                )
            },
        )
        if label:
            return [
                event,
                {
                    **label,
                    **{
                        k: event[k]
                        for k in (
                            "schema",
                            "sessionId",
                            "instId",
                            "decisionId",
                            "predictionId",
                            "predictionKind",
                        )
                    },
                    "eventId": stable_id("label", event["eventId"]),
                },
            ]
    elif kind == "order":
        event.update(
            state=row.get("state")
            if row.get("state")
            in (
                "intent",
                "reserved",
                "submitting",
                "accepted",
                "unknown",
                "live",
                "partially_filled",
                "filled",
                "canceled",
                "mmp_canceled",
                "rejected",
            )
            else None,
            ordType=row.get("ordType") if row.get("ordType") in ("ioc", "market") else None,
            reduceOnly=row.get("reduceOnly") if type(row.get("reduceOnly")) is bool else None,
            createdAt=time_ms(row.get("createdAt")),
            updatedAt=time_ms(row.get("updatedAt")),
            sz=amount(row, "sz", positive=True),
            px=amount(row, "px", positive=True),
            accFillSz=amount(row, "accFillSz")
            if row.get("state") in ORDER_REPORTS and row["source"] != "local" and event["ordId"]
            else None,
        )
    elif kind == "fill":
        price = amount(row, "fillPx", positive=True)
        bps = slippage_bps(row, price)
        event.update(
            tradeId=stable_id("trade", symbol, row.get("tradeId")),
            fillTime=time_ms(row.get("fillTime")),
            fillPx=price,
            fillSz=amount(row, "fillSz", positive=True),
            fee=amount(row, "fee") if row.get("feeCcy") == "USDT" else None,
            feeCcy="USDT" if row.get("feeCcy") == "USDT" else None,
            fillPnl=amount(row, "fillPnl"),
            **{
                k: amount(row, k)
                for k in ("fillNet", "actualFeeBps")
                if row.get("feeCcy") == "USDT" and k in row
            },
            slippageBps=format(bps, ".8f") if bps is not None else None,
            slippageSource="fill_vs_reference" if bps is not None else None,
        )
    elif kind == "account":
        if "symbolTotals" in row:
            event.update(
                reductionsPerHour=amount(row, "reductionsPerHour"),
                symbolTotals=totals(row),
                **{k: order_count(row.get(k)) for k in results.COUNTS},
            )
        if "portfolio" in row:
            book = row["portfolio"]
            legs = objects(book["items"])
            if (
                len(legs) > event.get("strategyLimit", 3)
                or book["limit"] != event.get("strategyLimit", 3)
                or type(book["verified"]) is not bool
            ):
                raise Rejected("组合快照异常")
            event.update(portfolioItems=[], portfolioVerified=book["verified"])
            if book.get("budgetState") in (
                "open",
                "full",
                "drift",
                "symbol_drift",
                "risk_cap",
                "gross_cap",
                "margin_cap",
                "available",
            ):
                event["budgetState"] = book["budgetState"]
            for k in (
                "gross",
                "reservedMargin",
                "riskNormal",
                "riskBackup",
                "grossLimit",
                "normalLimit",
                "backupLimit",
            ):
                event[k] = amount(book, k)
            for k in (
                "grossExcess",
                "cashPool",
                "cashPerSeat",
                "cashRemaining",
                "cashReserve",
                "exitReserve",
                "usedMargin",
            ):
                if book.get(k) is not None:
                    event[k] = amount(book, k)
            for leg in legs:
                if (
                    leg["direction"] not in ("long", "short")
                    or leg["report"]
                    not in (*ORDER_REPORTS, "unknown", "accepted", "intent", "rejected")
                    or any(type(leg[k]) is not bool for k in ("covered", "reducing"))
                ):
                    raise Rejected("组合快照异常")
                event["portfolioItems"].append(
                    {
                        **(
                            {
                                "plannedMargin": amount(leg, "plannedMargin"),
                                "plannedNotional": amount(leg, "plannedNotional"),
                                "leverage": leg["leverage"],
                            }
                            if event.get("fullBudget")
                            and type(leg.get("leverage")) is int
                            and 1 <= leg["leverage"] <= 10
                            else {}
                        ),
                        "instId": check_symbol(leg["instId"]),
                        "exitAt": time_ms(leg["exitAt"]),
                        **{k: leg[k] for k in ("covered", "reducing", "direction", "report")},
                        **{
                            k: amount(leg, k)
                            for k in (
                                "normalPx",
                                "backupPx",
                                "reservedMargin",
                                "riskNormal",
                                "riskBackup",
                                "gross",
                                "margin",
                                "notional",
                                "quantity",
                                "filled",
                            )
                        },
                    }
                )
        event.update(
            **{field: amount(row, field) for field in BALANCES},
            **{
                k: amount(row, k)
                for k in (
                    "changeAmount",
                    "changePercent",
                    "netTransfers",
                    "tradingFees",
                    "fundingTotal",
                )
            },
            **{k: time_ms(row.get(k)) for k in ("sampledAt", "startedAt", "billsThrough")},
            balanceAt=time_ms(row.get("balanceAt")),
            positions=positions(row),
            openOrders=order_count(row.get("openOrders")),
            stops=order_count(row.get("stops")),
        )
    elif kind == "session":
        event.update(
            **{
                k: digest(row.get(k))
                for k in ("experimentSha256", "manifestSha256", "modelSha256", "modelDigest")
            },
            startedAt=time_ms(row.get("startedAt")),
            nextTargetAt=time_ms(row.get("nextTargetAt")),
            ruleVersion=rule_version(row),
            model=model_name(row.get("model")),
            state=row.get("state")
            if row.get("state")
            in (
                "running",
                "observing",
                "finishing",
                "paused",
                "blocked",
                "research_only",
                "recovering",
                "started",
                "ended",
                "stopped",
                "error",
            )
            else None,
        )
    return [event]


def export_page(conn, rows, through, cutoff, more):
    if not rows or any(at > cutoff for _, at, _ in rows):
        raise Rejected("研究导出范围无效")
    lines = [
        json.dumps(
            demo_a13.observation(event),
            ensure_ascii=True,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        for key, at, row in rows
        for event in record(conn, key, at, row, cutoff, through)
    ]
    raw = ("\n".join(lines) + "\n").encode("utf-8")
    if len(raw) > 2_000_000:
        raise Rejected("研究导出页面过大")
    return {
        "schema": SCHEMA,
        "sessionId": stable_id("session", rows[0][2]["sessionId"]),
        "lines": lines,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "through": through,
        "at": cutoff,
        "before": rows[-1][0] if more else None,
    }
