"""独立 BTC 900 秒官方模拟探索。模型提供数字，授权、周期、风险与退出均归宿主。"""

from datetime import UTC, datetime
from uuid import uuid4

from .okx.wire import Endpoint, number
from .provmo3m.observation import next_target
from .updates.payload import require, sha
from .updates.research_replay import BTC, ETH, MINUTE, QUANTILES, finite

MODEL = "ProvMO-15M"
STEP = 900_000
CONTRACT = sha(
    b"autosali.bcd.900.v1/OKX-demo/BTC-USDT-SWAP/direction-mean-agree/q05-q95-100bp/min-ioc/isolated-net/one/fee5/review900/same-side-protected-no-add"
)
INVALID = "15 分钟部署权重、签发时钟、方向或风险区间未核实"
WAIT = "等待下一次十五分钟预测，行情缺失或迟到不补单。"


def target(at):
    return next_target(at, 900)


def market_rows(features, symbol, end, names, count):
    """匿名 OKX，按实际收到及解析时间登记。返回的最后一根结束于 end。"""
    require(symbol in (BTC, ETH) and 0 < count <= 300, INVALID)
    rows = features._get(
        Endpoint.CANDLES, {"instId": symbol, "bar": "1m", "after": str(end), "limit": str(count)}
    )
    received = features.account_clock()
    require(len(rows) == count and received >= end, INVALID)
    result = []
    for i, r in enumerate(reversed(rows)):
        t = end - (count - i) * MINUTE
        require(isinstance(r, list) and len(r) == 9 and r[0] == str(t) and r[8] == "1", INVALID)
        o, h, low, c, v = [number(x, positive=True) for x in r[1:6]]
        require(low <= min(o, c) and h >= max(o, c), INVALID)
        values = dict(
            zip(("open", "high", "low", "close", "volume"), (o, h, low, c, v), strict=True)
        )
        result.append(
            {
                "open_ms": t,
                "confirmed": True,
                "received_ms": received,
                **{name: float(values[name]) for name in names},
            }
        )
    ready = features.account_clock()
    require(ready >= received, INVALID)
    for row in result:
        row["ready_ms"] = ready
    return result


class Market:
    def __init__(self):
        self.bars = {}
        self.eth = []
        self.month = None

    def collect(self, features, t, at, *, monthly):
        """分批预热，永不跨月续接指标。缺失的跨市场输入明确标记不可用。"""
        date = datetime.fromtimestamp(t // 1000, UTC)
        month = int(date.replace(day=1, hour=0, minute=0).timestamp() * 1000)
        if self.month != month:
            self.bars.clear()
            self.eth.clear()
            self.month = month
        end = t - MINUTE
        first = min(month, end - 61 * MINUTE) if monthly else end - 61 * MINUTE
        last = min(end, at // MINUTE * MINUTE)
        self.bars = {k: v for k, v in self.bars.items() if first <= k < end}
        # 先读最早缺口，分散预热开销。最后窗口单独检查 ETH。
        left = next((k for k in range(first, last, MINUTE) if k not in self.bars), last)
        if left < last:
            stop = min(last, left + 300 * MINUTE)
            rows = market_rows(
                features,
                BTC,
                stop,
                ("open", "high", "low", "close", "volume"),
                (stop - left) // MINUTE,
            )
            self.bars.update((r["open_ms"], r) for r in rows)
        if last == end and (not self.eth or self.eth[-1]["open_ms"] != end - MINUTE):
            self.eth = market_rows(features, ETH, end, ("close", "volume"), 31)
        if last < end or len(self.bars) != (end - first) // MINUTE or not self.eth:
            return None
        btc = [self.bars[k] for k in range(first, end, MINUTE)]
        require(max(r["ready_ms"] for r in btc + self.eth) <= t - 10000, INVALID)
        return {
            "target_start_ms": t,
            "horizon_seconds": 900,
            "as_of_ms": t - 5000,
            "primary": {"symbol": BTC, "bars": btc},
            "secondary": {"symbol": ETH, "bars": self.eth},
            "dual": None,
            "continuation": False,
            "missing": [],
        }


def side(output):
    p, score, mean, lo, mid, hi = (
        output[k] for k in ("probability_up", "decision_score", "return_bps", *QUANTILES)
    )
    require(
        all(finite(v) for v in (p, score, mean, lo, mid, hi))
        and 0 < p < 1
        and 0 < score < 1
        and lo <= mid <= hi
        and output["decision_up"] is (score >= 0.5),
        INVALID,
    )
    if score >= 0.5 and mean > 0 and lo >= -100:
        return "long"
    if score < 0.5 and mean < 0 and hi <= 100:
        return "short"
    return "flat"


def forecast(deployment, req, clock):
    t = req["target_start_ms"]
    at = clock()
    require(deployment.valid(t) and t - 5000 <= at < t, INVALID)
    output = deployment.predict(req)
    generated = clock()
    require(
        at <= generated < t
        and output["target_start_ms"] == t
        and output["target_end_ms"] == t + STEP
        and output["horizon_seconds"] == 900
        and output["symbol"] == BTC
        and output["input_cutoff_utc_ms"] == t - MINUTE
        and output["scope"] == "okx-demo-prediction"
        and output["environment"] == "okx-demo"
        and output["demo_input"] is True
        and output["orders_allowed"] is False
        and output["execution_enabled"] is False
        and output["zip_sha256"] == deployment.digest
        and output["receipt_deadline_exclusive_ms"] == t
        and t - 5000 <= output["inference_started_ms"] <= output["issued_at_ms"] < t
        and output["observation_freeze_ms"] == t - 10000
        and output["live_enabled"] is False
        and output["simulated_clock"] is False,
        INVALID,
    )
    trade = side(output)
    return {
        "kind": "forecast",
        "predictionKind": "fifteen_minute",
        "instId": BTC,
        "model": MODEL,
        "modelDigest": deployment.digest,
        "experimentSha256": CONTRACT,
        "decisionId": uuid4().hex,
        "horizon_seconds": 900,
        "targetStart": t,
        "targetEnd": t + STEP,
        "generatedAt": generated,
        "inputEnd": t - MINUTE,
        "issuedAt": output["issued_at_ms"],
        "observationFreeze": output["observation_freeze_ms"],
        "availableAt": generated,
        "decisionUp": output["decision_up"],
        "decisionScore": output["decision_score"],
        "side": trade,
        "probabilityUp": str(output["probability_up"]),
        "expectedReturnBps": str(output["return_bps"]),
        "referencePx": str(req["primary"]["bars"][-1]["close"]),
        "q05Bps": output["q05_bps"],
        "q50Bps": output["q50_bps"],
        "q95Bps": output["q95_bps"],
        "decisionSource": output["decision_source"],
        "meanSource": output["mean_source"],
        "quantileSources": output["quantile_sources"],
        "costCovered": abs(output["return_bps"]) > 10,
    }


def authorize(deployment, row, at):
    t = row["targetStart"]
    require(
        row["modelDigest"] == deployment.digest
        and deployment.valid(t)
        and row["experimentSha256"] == CONTRACT
        and row["instId"] == BTC
        and row["predictionKind"] == "fifteen_minute"
        and row["horizon_seconds"] == 900
        and t == target(t - 1)
        and row["targetEnd"] == t + STEP
        and t - 5000 <= row["generatedAt"] <= row["committedAt"] < t <= at < t + MINUTE
        and row["side"] in ("long", "short")
        and row["side"]
        == side(
            {
                "decision_up": row["decisionUp"],
                "decision_score": row["decisionScore"],
                "probability_up": float(row["probabilityUp"]),
                "return_bps": float(row["expectedReturnBps"]),
                "q05_bps": row["q05Bps"],
                "q50_bps": row["q50Bps"],
                "q95_bps": row["q95Bps"],
            }
        ),
        INVALID,
    )
    return row["side"]


def label(features, prior):
    rows = market_rows(features, BTC, prior["targetEnd"], ("close", "volume"), 16)
    require(rows[0]["open_ms"] + MINUTE == prior["targetStart"], INVALID)
    change = 10000 * (rows[-1]["close"] / rows[0]["close"] - 1)
    return {
        "kind": "forecast",
        "predictionKind": "fifteen_minute_label",
        "instId": BTC,
        "decisionId": prior["decisionId"],
        "horizon_seconds": 900,
        "targetStart": prior["targetStart"],
        "targetEnd": prior["targetEnd"],
        "availableAt": rows[-1]["ready_ms"],
        "actualBps": change,
        "actualUp": change > 0,
    }


class Run:
    """单次确认绑定一个本机部署快照。预测先写账本，过期、断线及重启均不重发。"""

    def __init__(self, deployment, at):
        self.deployment = deployment
        self.market = Market()
        self.next = target(at)
        self.request = self.registered = None
        self.entered = 0

    def consume(self, row, at):
        require(self.registered is not None and self.registered == row, INVALID)
        self.registered = None
        return authorize(self.deployment, row, at)

    def step(self, session, account):
        api = session._binding.api
        at = session.timeline_ms()
        due = session._state.get("fifteenDue", [])
        if due and at >= due[0]["targetEnd"] and not session._state.get("pending"):
            try:
                event = label(api.features, due[0])
            except (ValueError, ArithmeticError, OSError):
                if at >= due[0]["targetEnd"] + 120000:
                    session._save(
                        {
                            "kind": "risk",
                            "reason": "900 秒标签连续确认线缺失",
                            "decisionId": due[0]["decisionId"],
                        },
                        fifteenDue=due[1:],
                    )
            else:
                session._save(event, fifteenDue=due[1:])
                session._view["fifteenLabel"] = event
        if self.registered and at >= self.registered["targetStart"]:
            row = self.registered
            self.entered = 0
            if (
                at < row["targetStart"] + MINUTE
                and not session._review
                and account.flat()
                and not session._state.get("book")
                and row["side"] != "flat"
            ):
                try:
                    api.three_market()
                except (ValueError, OSError):
                    self.registered = None
                    session._view["experimentStatus"] = WAIT
                    return
                if session._active.is_set() and not session._closing.is_set():
                    session._view["experimentStatus"] = session._three_entry(
                        account, dict(row), self, {}
                    )
            self.registered = None
        if at >= self.next:
            self.request = None
            self.next = target(at)
        t = self.next
        session._view["nextFifteenAt"] = t
        if not self.deployment.valid(t):
            session._view["experimentStatus"] = "已超出部署有效期，仅核对回执及原仓退出。"
            return
        if at < t - 10000 and not self.request:
            try:
                self.request = self.market.collect(
                    api.features, t, at, monthly=self.deployment.monthly
                )
            except (ValueError, ArithmeticError, OSError):
                session._view["experimentStatus"] = WAIT
                return
        session._view["warmingFifteen"] = (
            not self.request and len(self.market.bars) < (t - self.market.month) // MINUTE - 301
            if self.market.month
            else False
        )
        if at < t - 5000 or self.request is None or session._state.get("fifteenLast", 0) >= t:
            return
        request, self.request = self.request, None
        self.next = target(t)
        try:
            row = forecast(self.deployment, request, api.account_clock)
        except (ValueError, ArithmeticError, OSError):
            session._view["experimentStatus"] = WAIT
            return
        session._save(row, fifteenDue=[*session._state.get("fifteenDue", []), row], fifteenLast=t)
        committed = api.account_clock()
        if not row["generatedAt"] <= committed < t:
            session._view["experimentStatus"] = WAIT
            return
        row = {**row, "committedAt": committed}
        self.registered = dict(row)
        session._view["fifteenPoint"] = row
        session._view["experimentStatus"] = (
            "方向与均值不合或尾部风险较高，本轮不入场。"
            if row["side"] == "flat"
            else "预测已冻结，等待起点及报价复核。费用可能超过预测收益。"
        )
