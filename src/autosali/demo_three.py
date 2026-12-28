"""本机 180 秒研究观察。仅接受固定纯数据包和公开成交线，没有账户或委托接口。"""

import io
import json
import math
import time
from datetime import datetime
from itertools import pairwise
from zipfile import ZipFile

from .okx.demo import DemoError
from .okx.wire import Rejected, check_symbol, now_ms, number, timestamp
from .updates.payload import decode, read, require, sha, trusted

MODEL = "ProvMO-3M 0.1.0"
SYMBOLS = ("BTC-USDT-SWAP", "ETH-USDT-SWAP")
PIN = "926ae6835bdaf674254652be923dca7e311c66d9e3c4c039ad637580f5f265cf"
MANIFEST = "5b050a52eb486dab3b0267e255d0633043ee7903a342f14b5d1708fd8b6e5f09"
WEIGHTS = "f9777aed19428b9b57f817f8bbcc43cd18a81b15a624009f9888a2b3b0b6790a"
FILE = "ProvMO-3M-0.1.0.zip"
PUBLIC = sha(
    b"autosali.3m.features.v1/anonymous-okx/history-candles/1m/31/confirmed/close-vol/same-linear-contract/demo-mark20bp/no-fallback"
)
PUBLIC_SOURCE = "okx_anonymous_trade_candles_1m"
BAR = 60_000
STEP = 180_000
COUNT = 31
COST = 10
IDENTITY = {"model": MODEL, "modelDigest": PIN, "modelSha256": WEIGHTS, "manifestSha256": MANIFEST}


def load(home):
    from .updates import unified

    pin = unified.state(home)
    if pin == unified.PACKAGE:
        return unified.cached(home)["3m"]
    require(pin is None, "三分钟预测已停用")
    require(home.is_absolute() and not home.is_symlink())
    return load_bytes(read(home / FILE, 63982))


def load_bytes(raw: bytes):
    """统一模型安装器只可传入已取出的冻结纯数据成员，始终独立复验。"""
    require(type(raw) is bytes and len(raw) == 63982)
    trusted(raw, PIN)
    with ZipFile(io.BytesIO(raw)) as archive:
        names = {"model.json", "evaluation.json", "targets.json", "inputs.json"}
        require(
            len(archive.namelist()) == 5 and set(archive.namelist()) == names | {"manifest.json"}
        )
        doc = archive.read("manifest.json")
        trusted(doc, MANIFEST)
        meta = decode(doc)
        require(
            meta["execution_enabled"] is False
            and meta["horizon_seconds"] == 180
            and meta["interval_seconds"] == 180
            and meta["reader"] == "provmo.3m.offline.v1"
            and meta["status"] == "research_candidate"
            and set(meta["members"]) == names
        )
        files = {}
        for name in names:
            spec = meta["members"][name]
            data = archive.read(name)
            require(len(data) == spec["bytes"])
            trusted(data, spec["sha256"])
            files[name] = data
    trusted(files["model.json"], WEIGHTS)
    model = decode(files["model.json"])
    require(
        model["family"] + " " + model["version"] == MODEL and tuple(model["symbols"]) == SYMBOLS
    )
    # 两份冻结向量只用于本机一致性核验，标签不进入评分器。
    for symbol in SYMBOLS:
        sample = decode(files["inputs.json"])["examples"][symbol]
        expected = decode(files["targets.json"])["examples"][symbol]
        anchor = sample["as_of_ms"] // BAR * BAR
        require(sample["symbol"] == symbol and anchor + STEP == expected["target_end_ms"])
        bars = sample["candles"]
        require(
            all(
                b["confirmed"] is True and b["open_ms"] == anchor - (COUNT - i) * BAR
                for i, b in enumerate(bars)
            )
        )
        p, r = score(model, anchor, [b["close"] for b in bars], [b["volume"] for b in bars])
        require(
            abs(p - expected["probability_up"]) < 1e-10
            and abs(r - expected["expected_return_bps"]) < 1e-10
        )
    return model


def score(model, anchor, closes, volumes):
    require(
        anchor % BAR == 0
        and anchor >= datetime.fromisoformat(model["calibration_utc"][1]).timestamp() * 1000
    )
    require(len(closes) == len(volumes) == COUNT)
    c, v = list(map(float, closes)), list(map(float, volumes))
    require(all(math.isfinite(x) and x > 0 for x in c + v))
    returns = [y / x - 1 for x, y in pairwise(c)]
    lo, hi = min(c[1:]), max(c[1:])
    features = [c[-1] / c[-k - 1] - 1 for k in (1, 3, 10, 30)]
    for span in (10, 30):
        features.append(math.sqrt(math.fsum(x * x for x in returns[-span:]) / span))
    features.extend(
        [(c[-1] - lo) / (hi - lo) if hi > lo else 0.5, 10 * math.fsum(v[-3:]) / math.fsum(v[1:])]
    )
    vector = [1.0]
    for feature, center, scale in zip(features, model["mean"], model["std"], strict=True):
        z = (feature - center) / scale
        require(math.isfinite(z))
        vector.append(max(-6.0, min(6.0, z)))

    def linear(key):
        return math.fsum(a * b for a, b in zip(model[key], vector, strict=True))

    return 1 / (1 + math.exp(-linear("logit"))), linear("return_bps")


GAPS = {
    "public_expired": "公开合约清单已过期，需重新核实。",
    "spec": "公开市场无相符的 USDT 线性永续面值，未预测。",
    "zero_volume": "31 分钟历史窗口含零成交量分钟。",
    "incomplete": "31 分钟输入不足或尚未收盘确认。",
    "discontinuous": "分钟时间戳缺口、重复或锚点不符。",
    "clock": "读取跨整分钟或时钟异常。",
    "bar_anchor": "本机与交易所分钟锚点不一致。",
    "bar_rollover": "跨分钟后原窗口已过期。",
    "bar_skew": "交易所与本机时差超过一秒。",
    "unconfirmed": "窗口含未确认的分钟线。",
    "transport": "读取超时或行情连接中断。",
    "rate_limit": "行情接口限频。",
    "invalid": "行情格式或模型输入不符。",
}


def diagnose(rows, t, exc):
    from .okx.features import MISMATCH

    if isinstance(exc, DemoError) and str(exc) == MISMATCH:
        return "spec"
    check = getattr(exc, "diagnostic", None)
    if check in ("bar_anchor", "bar_skew", "bar_rollover", "public_expired"):
        return check
    kind = getattr(exc, "kind", None)
    if kind in ("network", "timeout"):
        return "transport"
    if kind == "rate_limit":
        return kind
    if isinstance(exc, DemoError) and str(exc) in ("分钟行情时钟或合约不符", "分钟行情已过期"):
        return "clock"
    if not isinstance(rows, list):
        return "invalid"
    if len(rows) > COUNT or any(not isinstance(r, list) or len(r) != 9 for r in rows):
        return "invalid"
    if len(rows) != COUNT:
        return "incomplete"
    try:
        for i, r in enumerate(rows):
            if not isinstance(r, list) or len(r) != 9:
                return "invalid"
            if r[8] != "1":
                return "unconfirmed" if r[8] == "0" else "invalid"
            if timestamp(r[0]) != t - (i + 1) * BAR:
                return "discontinuous"
            o, h, l, c = [number(x, positive=True) for x in r[1:5]]
            if not l <= min(o, c) <= max(o, c) <= h:
                return "invalid"
            for field in r[5:8]:
                number(field)
        if any(number(r[5]) == 0 for r in rows):
            return "zero_volume"
        if now_ms() >= t + BAR:
            return "bar_rollover"
    except (Rejected, TypeError, ArithmeticError):
        pass
    return "invalid"


def report_gap(rows, t, exc, symbol, on_fault):
    gap = diagnose(rows, t, exc)
    # 正常筛除、可见的输入不足和跨分钟重排仍计入覆盖，不能登记为接口故障。
    normal = {"spec", "zero_volume", "unconfirmed", "incomplete", "bar_rollover", "bar_anchor"}
    if on_fault and gap not in normal:
        error = exc if isinstance(exc, DemoError) else DemoError("validation", "分钟线校验失败")
        error.market_symbol = check_symbol(symbol)
        if not error.diagnostic and error.kind in ("validation", "protocol"):
            error.diagnostic = "bar_sequence" if gap == "discontinuous" else "bar_format"
        on_fault(error, "market")
    return gap


def window(rows, t):
    require(isinstance(rows, list) and len(rows) == COUNT)
    prices, volumes = [], []
    for i, row in enumerate(reversed(rows)):
        require(
            isinstance(row, list)
            and len(row) == 9
            and row[8] == "1"
            and timestamp(row[0]) == t - (COUNT - i) * BAR
        )
        o, h, l, c, _, _, _ = [number(x, positive=True) for x in row[1:8]]
        require(l <= min(o, c) <= max(o, c) <= h)
        prices.append(row[4])
        volumes.append(row[5])  # OKX vol，合约张数
    return prices, volumes


def window_digest(symbol, anchor, c, v):
    return sha(json.dumps([symbol, anchor, c, v], separators=(",", ":")).encode())


def assess(api, model, symbol, at, prior, fixture, *, due=(), extrapolate=False, on_fault=None):
    """上一轮结果只用于去重和补记到期观察，不将缺失时段当成新预测。"""
    check_symbol(symbol)
    require(symbol in SYMBOLS or extrapolate is True)
    t = at // BAR * BAR
    public = getattr(api, "features", None)
    scope = PIN if not public else PIN + "/" + PUBLIC
    key = sha(f"{scope}/{symbol}/{t}".encode())
    base = dict(
        kind="risk",
        instId=symbol,
        **IDENTITY,
        barMs=BAR,
        horizonMs=STEP,
        cadenceMs=STEP,
        dataSource="fixture" if fixture else "okx_public_history_candles_1m",
        trainingEligible=False,
        modelExecutionEnabled=False,
        costBps=COST,
    )
    if public:
        base.update(featureSha256=PUBLIC, dataSource="fixture" if fixture else PUBLIC_SOURCE)
        if symbol in public.specs:
            base.update(public.metadata(symbol))
    row = dict(
        base, assessedAt=at, nextAt=at + STEP, predictionKind="three_minute", forecastKeySha256=key
    )
    if prior and prior["targetStart"] <= t < prior["targetEnd"]:
        original = sha(f"{scope}/{symbol}/{prior['targetStart']}".encode())
        require(prior["forecastKeySha256"] == original and prior["generatedAt"] <= at)
        return dict(prior, assessedAt=at, nextAt=at + STEP, reused=True), []
    rows = None
    try:
        require(not prior or prior["targetStart"] < t)
        rows, received = api.research_minutes(symbol, t)
        c, v = window(rows, t)
        ready = time.time_ns(), time.monotonic_ns()
        p, r = score(model, t, c, v)
        generated = getattr(api, "account_clock", now_ms)()
        require(t <= at <= received <= generated < t + BAR)
    except (Rejected, ValueError, TypeError, ArithmeticError, KeyError, OSError) as exc:
        if isinstance(exc, DemoError) and exc.kind not in {
            "network",
            "timeout",
            "rate_limit",
            "validation",
            "protocol",
        }:
            raise
        gap = report_gap(rows, t, exc, symbol, on_fault)
        row.update(predictionKind="three_minute_gap", gapReason=gap, reason=GAPS[gap])
        if gap == "zero_volume":
            zeros = [timestamp(r[0]) for r in rows if not number(r[5])]
            row.update(
                zeroMinutes=len(zeros),
                lastZeroAt=max(zeros),
                inputStart=t - COUNT * BAR,
                inputEndExclusive=t,
                receivedAt=received,
            )
        return row, [row]
    row.update(
        receivedAt=received,
        generatedAt=generated,
        inputStart=t - COUNT * BAR,
        inputEndExclusive=t,
        inputCloses=c,
        inputVolumes=v,
        inputSha256=window_digest(symbol, t, c, v),
        targetStart=t,
        targetEnd=t + STEP,
        referencePx=c[-1],
        probabilityUp=f"{p:.16f}",
        expectedReturnBps=f"{r:.16f}",
        reason="已记录三分钟模型预测。",
    )
    recorder = getattr(api, "_research_record", None)
    if recorder is not None and not fixture:
        recorder.enqueue(
            "capture",
            key,
            symbol,
            "public_live" if public else "demo",
            rows,
            getattr(rows, "recv", None),
            ready,
            p,
            r,
        )
    events = [row]
    events.extend(labels(base, t, c, received, due))
    return row, events


def labels(base, t, c, received, due):
    events = []
    for prior in due:
        if (
            prior.get("featureSha256") != base.get("featureSha256")
            or prior.get("dataSource") != base["dataSource"]
        ):
            continue
        end = prior["targetEnd"]
        if end > t:
            continue
        lag = (t - end) // BAR
        label = dict(
            base,
            predictionKind="three_minute_label",
            forecastKeySha256=prior["forecastKeySha256"],
            experimentSha256=prior["experimentSha256"],
            scanAt=prior.get("scanAt"),
            spreadBps=prior.get("spreadBps"),
            targetStart=prior["targetStart"],
            targetEnd=end,
            receivedAt=received,
            reason="到期收盘价缺失。",
        )
        if 0 <= lag < COUNT:
            price = c[-lag - 1]
            ref = number(prior["referencePx"], positive=True)
            label.update(
                targetClose=price,
                referencePx=prior["referencePx"],
                labelUp=number(price) > ref,
                reason="到期分钟收盘价已确认，仅供研究。",
            )
        events.append(label)
    return events


def closing_labels(api, journal, at, *, pending=None, on_fault=None, deadline=None):
    """收尾优先核实仓位。只在空仓后处理本会话已到期的标签，不再发报。"""
    from time import monotonic

    t = at // BAR * BAR
    is_public = bool(getattr(api, "features", None)) or getattr(api, "anonymous", False)
    if bool(getattr(journal, "feature", None)) != is_public:
        return
    if pending is None:
        _, pending = journal.three_history(at)
    instant = getattr(api, "account_clock", now_ms)
    reads = 0
    for symbol, due in list(pending.items()):
        if not any(p["targetEnd"] <= t for p in due):
            continue
        if instant() - at > 2000 or reads >= 8 or (deadline and monotonic() >= deadline):
            break
        reads += 1
        pending.pop(symbol)
        rows = None
        try:
            rows, received = api.research_minutes(symbol, t)
            c, _ = window(rows, t)
            require(t <= at <= received <= instant() < t + BAR)
        except (Rejected, OSError, ValueError, TypeError, ArithmeticError) as exc:
            if (
                isinstance(exc, DemoError)
                and exc.kind
                in (
                    "clock",
                    "environment",
                    "account",
                    "permission",
                    "ip",
                    "authentication",
                    "redirect",
                )
                and on_fault
            ):
                raise
            report_gap(rows, t, exc, symbol, on_fault)
            continue
        base = dict(
            kind="risk",
            instId=symbol,
            **IDENTITY,
            barMs=BAR,
            horizonMs=STEP,
            cadenceMs=STEP,
            dataSource="fixture" if journal.fixture else "okx_public_history_candles_1m",
            trainingEligible=False,
            modelExecutionEnabled=False,
            costBps=COST,
        )
        if getattr(journal, "feature", None) == PUBLIC:
            base.update(
                featureSha256=PUBLIC, dataSource="fixture" if journal.fixture else PUBLIC_SOURCE
            )
        yield from labels(base, t, c, received, due)


def final_labels(api, journal, at):
    """交易已核清。标签最多等待一秒，后台只能读取匿名行情，不能访问数据库。"""
    from queue import Empty, Queue
    from threading import Thread
    from time import monotonic
    from types import SimpleNamespace

    _, due = journal.three_history(at)
    if not any(row["targetEnd"] <= at for rows in due.values() for row in rows):
        return []
    market = api.public_minutes()
    if bool(getattr(journal, "feature", None)) != bool(getattr(api, "features", None)):
        return []
    source = SimpleNamespace(fixture=journal.fixture, feature=getattr(journal, "feature", None))
    results = Queue()
    expires = monotonic() + 1

    def collect():
        try:
            for row in closing_labels(market, source, at, pending=due, deadline=expires):
                results.put(row)
        except (Rejected, RuntimeError, OSError, ValueError, TypeError, ArithmeticError, KeyError):
            return
        finally:
            results.put(None)

    Thread(target=collect, name="public-labels", daemon=True).start()
    events = []
    while True:
        try:
            row = results.get(timeout=max(0, expires - monotonic()))
        except Empty:
            break
        if row is None:
            break
        events.append(row)
    return events
