"""在会话只读快照内核对方向。仅关联同场、同决策、同合约和同一平台委托。"""

from . import demo_research as research

ACTIONS = {
    ("buy", False): ("open_long", "买入开多"),
    ("sell", False): ("open_short", "卖出开空"),
    ("sell", True): ("close_long", "卖出平多"),
    ("buy", True): ("close_short", "买入平空"),
}


def action(row):
    if type(row.get("reduceOnly")) is not bool:
        return None, None
    return ACTIONS.get((row.get("side"), row["reduceOnly"]), (None, None))


def link(conn, sid, rows, through, *, low=0):
    fills = [
        r for _, _, r in rows if r["kind"] == "fill" and r.get("decisionId") and r.get("ordId")
    ]
    if not fills:
        return
    orders = conn.execute(
        """SELECT payload FROM snapshots WHERE category='demo_events'
           AND payload->>'sessionId'=%s AND id BETWEEN %s AND %s AND payload->>'kind'='order'
           AND payload->>'ordId'=ANY(%s)""",
        (sid, low, through, [r["ordId"] for r in fills]),
    )

    def key(r):
        return tuple(r.get(k) for k in ("decisionId", "instId", "ordId", "side", "clOrdId"))

    flags = {}
    for (order,) in orders:
        if type(order.get("reduceOnly")) is bool:
            flags.setdefault(key(order), set()).add(order["reduceOnly"])
    for fill in fills:
        values = flags.get(key(fill), set())
        if len(values) == 1:
            fill["reduceOnly"] = next(iter(values))
        else:
            fill.pop("reduceOnly", None)


def scan(row):
    def n(field):
        count = research.order_count(row.get(field))
        return str(count) if count is not None else "未知"

    gaps = row.get("scanGaps")
    reasons = []
    if isinstance(gaps, dict):
        for code, reason in research.three.GAPS.items():
            if count := research.order_count(gaps.get(code)):
                reasons.append(f"{count} 个{reason}")
    values = [
        research.order_count(row.get(k)) for k in ("scanTotal", "scanEligible", "scanQuoteExcluded")
    ]
    excluded = "未知"
    if None not in values and values[0] >= sum(values[1:]):
        excluded = str(
            values[0] - sum(values[1:]) - (research.order_count(row.get("scanPublicExcluded")) or 0)
        )
    line = (
        f"发现 {n('scanTotal')} · 规格排除 {excluded} · 公开规格筛除 {n('scanPublicExcluded')} · 报价排除 {n('scanQuoteExcluded')}"
        f" · 可扫 {n('scanEligible')} · 已扫 {n('scanVisited')} · 待扫 {n('scanRemaining')}"
        f" · 有效预测 {n('scanPredicted')} · 风控未通过 {n('scanRefused')} · 同窗复用 {n('scanReused')}"
    )
    return "  ".join([line, *reasons])


def describe(event, row, stamp):
    # 落账时间用于稳定翻页。成交、回执、模型生成和本机发送分别使用各自的证据。
    facts = event["facts"]

    def fact(label, value):
        if value is not None:
            facts.append({"label": label, "value": value})

    def time(field):
        t = research.time_ms(row.get(field))
        return stamp(t) if t else "未知"

    kind = row["kind"]
    prediction = row.get("predictionKind")
    if kind in ("order", "fill"):
        _, name = action(row)
        if name is None:
            name = {"buy": "买入", "sell": "卖出"}.get(row.get("side"), "方向未知") + " · 开平未知"
        event["title"] = name + " · " + ("逐笔成交" if kind == "fill" else event["title"])
        fact("reduceOnly", {True: "是", False: "否"}.get(row.get("reduceOnly"), "未知"))
        if kind == "fill":
            fact("成交时间", time("fillTime"))
        elif check := research.unsent(row):
            event["title"] = name + " · 提交前未发送"
            fact("本机提交", "未发送")
            fact("检查项", check)
        elif row.get("state") not in ("intent", "reserved"):
            fact("本机提交", time("submittedAt"))
            fact("回执时间", time("updatedAt"))
            if row.get("state") in ("rejected", "canceled", "mmp_canceled") and not row.get(
                "reason"
            ):
                fact("原因", "未记录")
    elif prediction == "three_scan":
        event["title"] = "三分钟扫描 · " + time("scanAt")
        event["detail"] = scan(row)
        if row.get("scanStatus") == "unavailable":
            event["detail"] = "本轮未能核实行情，不新增。"
        fact("完成时间", time("scanDone"))
        opened = row.get("_opened", set())
        fact(
            "本轮新开",
            "已核实 "
            + str(len(opened))
            + " 币"
            + (" · " + "、".join(sorted(opened)) if opened else ""),
        )
        for label, names in row.get("_groups", {}).items():
            fact(label, "、".join(sorted(names)))
    elif prediction == "three_minute":
        side = {"long": "做多", "short": "做空", "flat": "空仓"}.get(row.get("side"), "未知")
        event["title"] = "模型目标 · " + side
        fact("生成时间", time("generatedAt"))
        if row.get("strategySha256"):
            rule = research.exploration.from_fields(row).rule
            fact(
                "入场阈值",
                f"多 ≥ {rule.longPercent}% · 空 ≤ {rule.shortPercent}% · 预测同向且绝对值 > {rule.floorBps} 基点",
            )
        if (
            not row.get("strategySha256")
            and row.get("experimentSha256") == research.exploration.CONTRACT
        ):
            fact("冻结策略", "内置组合 v3")
            fact("本场币种上限", "3")
        if row.get("positionDecision") == "hold":
            fact("持仓决策", "持有 · 不加仓")
        elif side == "空仓":
            fact("开仓决策", "未交易 · 不新增")
    elif kind == "risk" and row.get("reviewCode"):
        fact(
            "执行",
            "保持原仓和保护，不下新单"
            if row["reviewCode"] == "renew"
            else "退出意图，成交以回执为准",
        )
    elif kind == "risk" and row.get("decisionId"):
        event["title"] = "执行复核"
    elif kind == "decision":
        fact("生成时间", time("generatedAt"))
    if prediction == "three_scan" and row.get("experimentSha256") == research.exploration.CONTRACT:
        fact("冻结策略", "内置组合 v3")
        fact("本场币种上限", "3")
    if (kind in ("decision", "order", "fill") or prediction == "three_minute") and not any(
        f["label"] == "冻结策略" for f in facts
    ):
        fact("冻结策略", research.rule_version(row) or "未记录")
    return event


def groups(conn, sid, rows, bounds):
    """将批次排除清单、逐币数据缺口归到同一轮，不把未扫当成失败。"""
    scans = {
        str(r["scanAt"]): r
        for _, _, r in rows
        if r.get("predictionKind") == "three_scan" and r.get("scanAt")
    }
    if not scans:
        return
    # 只对同一预测和同一平台委托的逐笔回报计数，受理、累计量及平仓不计。
    proven = conn.execute(
        """WITH events AS MATERIALIZED (
      SELECT payload AS p FROM snapshots WHERE category='demo_events' AND payload->>'sessionId'=%s
      AND id BETWEEN %s AND %s AND (payload->>'kind' IN ('order','fill') OR payload->>'predictionKind'='three_minute')
    ), entries AS (
      SELECT p->>'decisionId' decision, p->>'ordId' oid, p->>'instId' symbol,p->>'side' side
      FROM events WHERE p->>'kind'='order' AND p->>'ordId'<>''
      GROUP BY 1,2,3,4 HAVING bool_and(p->'reduceOnly'='false'::jsonb)
    )
    SELECT DISTINCT d.p->>'scanAt', e.symbol FROM entries e
      JOIN events f ON f.p->>'kind'='fill' AND f.p->>'decisionId'=e.decision
        AND f.p->>'ordId'=e.oid AND f.p->>'instId'=e.symbol AND f.p->>'side'=e.side
        AND f.p->>'tradeId' NOT IN ('','0') AND f.p->>'source' IN ('fixture','okx_demo')
        AND f.p->>'fillSz' ~ '^[0-9]+([.][0-9]+)?$' AND f.p->>'fillSz' ~ '[1-9]'
      JOIN events d ON d.p->>'predictionKind'='three_minute' AND d.p->>'decisionId'=e.decision
        AND d.p->>'instId'=e.symbol AND d.p->>'scanAt'=ANY(%s)""",
        (sid, *bounds, list(scans)),
    )
    for at, symbol in proven:
        scans[at].setdefault("_opened", set()).add(
            research.check_symbol(symbol).removesuffix("-USDT-SWAP")
        )
    events = conn.execute(
        """SELECT payload FROM snapshots WHERE category='demo_events'
       AND payload->>'sessionId'=%s AND id BETWEEN %s AND %s AND payload->>'scanAt'=ANY(%s)
       AND payload->>'predictionKind' IN ('three_scan','three_minute_gap')""",
        (sid, *bounds, list(scans)),
    )
    for (row,) in events:
        target = scans[str(row["scanAt"])].setdefault("_groups", {})
        if row["predictionKind"] == "three_minute_gap":
            label = research.three.GAPS.get(row.get("gapReason"), "输入缺失")
            names = [row.get("instId")]
        else:
            code = row.get("scanStatus")
            if code not in ("spec", "pending", "quote", "reused", *research.market.PUBLIC_FILTERS):
                continue
            label = research.market.STATUSES[code]
            names = row.get("scanSymbols", [])
        for name in names:
            target.setdefault(label, set()).add(
                research.check_symbol(name).removesuffix("-USDT-SWAP")
            )
