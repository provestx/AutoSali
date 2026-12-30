"""独立历史通道的固定能力。拒绝任何实时用途、不同架构、不同输入顺序和不明资料区间。"""

import re
from datetime import UTC, datetime, timedelta

from .historical import verify
from .payload import MODEL_FILES, decode, fields, require, sha, trusted, unpack, version
from .research_replay import BAD, BTC, HEADS, MINUTE, MODEL, _estimate, _vector, finite
from .targets import DYNAMIC, READERS, RENEWABLE, ROUTED, SINGLE, renewal_contract, validate_routes

LIMIT = 2 * 1024 * 1024
MAX_ROW = 12 * 1024 * 1024
RUNTIME = "provmo.bcd.historical.v1"
MODE = "仅允许纯数据历史复算，请勿把研究包用作当前模型"
CLOCK = {
    "utcGridSeconds": 900,
    "latestStartUTC": "23:30",
    "lastBarEndOffsetSeconds": -60,
    "inputFreezeOffsetSeconds": -10,
    "simulatedIssueOffsetSeconds": -5,
    "labelEndOffsetsSeconds": [0, 900],
    "confirmedEndpointsRequired": True,
}
INPUTS = ["BTC.ohlcv61", "ETH.cv31", "BTC.monthlyMACD_DMI.1m.3m", "dual.complete61"]
OUTPUTS = ["pUp", "direction", "returnBps", "q05Bps", "q50Bps", "q95Bps"]
BASIC = [
    "scaled1",
    "scaled3",
    "scaled10",
    "scaled30",
    "sign1",
    "sign3",
    "sign10",
    "sign30",
    "position30",
    "log_rms30",
    "log_rms_ratio",
    "log_volume",
]
TECHNICAL = [
    "macd_bp",
    "signal_bp",
    "hist_bp",
    "delta_macd_bp",
    "delta_hist_bp",
    "plus_di",
    "minus_di",
    "adx",
    "di_spread",
    "trend",
]
CHANNELS = [
    "signed_change",
    "signed_body",
    "location",
    "direction",
    "log_range",
    "log_volume",
    "volume_change",
    "abs_change",
]


def _time(value):
    require(isinstance(value, str) and value.endswith(("Z", "+00:00")), BAD)
    return datetime.fromisoformat(value)


def _period(meta, bank):
    current, stop = (_time(meta[k]) for k in ("first_utc", "end_exclusive_utc"))
    months = []
    for dt in (current, stop):
        require(dt.day == 1 and dt.time() == datetime.min.time(), BAD)
    while current < stop:
        require(len(months) < 12, BAD)
        month = current.strftime("%Y-%m")
        bounds = meta["rolling_A_bounds"][month]
        require(_time(bounds["latest_end"]) + timedelta(minutes=61) < current, BAD)
        for name, width in (("R", 12), ("C4", 15)):
            _estimate(bank[month][name], [0.0] * width)
        months.append(month)
        current = (current + timedelta(days=32)).replace(day=1)
    require(
        months
        and set(months) == bank.keys() == meta["rolling_A_bounds"].keys()
        and stop <= datetime.now(UTC),
        MODE,
    )
    return months


def _architecture(model):
    fields(model, "A", "B", "C", "D", "roles")
    a, b, c, d = HEADS
    require(
        model["roles"]
        == {
            "decision": b,
            "fallback": a,
            "mean": c,
            "probability": a,
            "risk": [b, d],
            "risk_rule": "equal-available-residuals",
            "threshold": 0.5,
            "window_months": 24,
        },
        BAD,
    )
    tree, net = model["B"], model["C"]
    require(
        tree["features"] == BASIC + [f"short_{w}m_{k}" for w in (1, 3) for k in TECHNICAL]
        and net["features"] == CHANNELS
        and [n["seed"] for n in net["nets"]] == [303, 1803, 3003]
        and _vector(model["D"], "attention_point_weights", 2) == [0, 0],
        MODE,
    )
    for name in ("B", "D"):
        q = _vector(model[name], "residuals", 3)
        require(q == sorted(q), BAD)
    # 同时检查未被黄金样例访问到的分支。
    stack = [(node, 0) for node in tree["trees"]]
    require(0 < len(stack) <= 512, BAD)
    while stack:
        node, depth = stack.pop()
        if type(node) is list:
            i, threshold, left, right = node
            require(type(i) is int and 0 <= i < 32 and finite(threshold) and depth < 32, BAD)
            stack.extend(((left, depth + 1), (right, depth + 1)))
        else:
            require(finite(node), BAD)


def _documents(raw, offer):
    trusted(raw, offer["digest"])
    require(len(raw) == offer["bytes"] <= LIMIT, BAD)
    files = unpack(raw)
    fields(files, *MODEL_FILES, "manifest.json")
    require(sum(map(len, files.values())) <= 2 * LIMIT, BAD)
    trusted(files["manifest.json"], offer["manifestSha256"])
    trusted(files["model.json"], offer["modelSha256"])
    docs = {k: decode(v) for k, v in files.items()}
    meta = docs["manifest.json"]
    require(meta["members"] == {k: sha(files[k]) for k in MODEL_FILES}, BAD)
    return docs


def validate(raw, offer):
    docs = _documents(raw, offer)
    meta = docs["manifest.json"]
    v = offer["version"]
    version(v)
    require(
        meta["schema"] == "provmo.simulation.bcd.v1"
        and meta["product"] == "ProvMO"
        and meta["version"] == v
        and meta["build"] == v + "-simulation-r1"
        and meta["model_id"] == MODEL
        and re.fullmatch("[a-f0-9]{40}", meta["source_commit"])
        and meta["window_months"] == 24
        and meta["symbol"] == BTC
        and meta["horizon_seconds"] == 900
        and meta["bar_seconds"] == 60
        and meta["purpose"] == "research-only"
        and meta["history_only"] is meta["simulated_clock"] is True
        and meta["live_enabled"] is meta["execution_enabled"] is meta["auto_install"] is False,
        MODE,
    )
    obs = meta["observation"]
    require(
        obs["id"] == "provmo"
        and obs["schema"] == "provmo.observation.requirements.v1"
        and obs["runtime"] == RUNTIME
        and obs["purpose"] == "research-only"
        and obs["version"] == v
        and version(obs["minProtocol"]) <= (1, 1, 0) < version(obs["beforeProtocol"])
        and obs["installable"]
        is obs["signedCatalog"]
        is obs["liveEnabled"]
        is obs["executionEnabled"]
        is False
        and obs["defaultHorizonSeconds"] == 900
        and obs["heads"]
        == [
            {
                "barSeconds": 60,
                "horizonSeconds": 900,
                "inputs": INPUTS,
                "lookback": 61,
                "outputs": OUTPUTS,
                "symbol": BTC,
            }
        ]
        and all(obs["time"][k] == val for k, val in CLOCK.items()),
        MODE,
    )
    _architecture(docs["model.json"])
    months = _period(meta, docs["model.json"]["A"])
    results = verify(docs)
    return docs, {
        "first": months[0],
        "last": months[-1],
        "verified": len(results),
        "example": results["all"],
    }


def deployment(raw, offer):
    docs = _documents(raw, offer)
    m = docs["manifest.json"]
    v = offer["version"]
    version(v)
    renewable = offer.get("schema") == RENEWABLE
    if renewable:
        require(m["runtime"] == DYNAMIC and offer.get("targetPolicy") is not None, MODE)
        renewal_contract(offer.get("renewal"))
        renewal_contract(m.get("renewal"))
        require(offer["revision"] == m["revision"], MODE)
    else:
        require("renewal" not in m and "renewal" not in offer, MODE)
    expected = {
        "schema": f"provmo.simulation.bcd.v{5 if renewable else READERS.get(m['runtime'], 0)}",
        "purpose": "official-demo-prediction-only",
        "environment": "okx-demo",
        "product": "ProvMO",
        "model_id": MODEL,
        "symbol" if m["runtime"] == SINGLE else "native_symbol": BTC,
        "version": v,
        "window_months": 24,
        "bar_seconds": 60,
        "horizon_seconds": 900,
        "grid_seconds": 900,
        "latest_utc_offset_seconds": 84600,
        "last_close_offset_s": -60,
        "input_freeze_offset_s": -10,
        "decision_offset_s": -5,
        "receipt_before_start": True,
        "label_offsets_seconds": [0, 900],
        "flat_is_up": False,
        "realtime_inference": True,
        "execution_enabled": False,
        "live_enabled": False,
        "orders_allowed": False,
        "strategy_approval": False,
        "auto_switch": renewable,
    }
    require(m["runtime"] in READERS, "当前部署需要未审核的推理运行时")
    require(
        offer.get("schema", f"provmo.simulation.bcd.index.v{READERS[m['runtime']]}")
        == f"provmo.simulation.bcd.index.v{5 if renewable else READERS[m['runtime']]}",
        MODE,
    )
    require(all(type(m[k]) is type(value) and m[k] == value for k, value in expected.items()), MODE)
    revision = m["revision"]
    require(
        type(revision) is int and revision >= 2 and m["build"] == f"{v}-simulation-r{revision}",
        MODE,
    )
    keys = ("latest_mature_label_ms", "frozen_ms", "valid_from_ms", "valid_until_ms")
    mature, frozen, first, until = (m[k] for k in keys)
    require(
        all(type(m[k]) is int for k in keys)
        and 0 < mature < frozen < first - 5000 < first < until
        and first % 900000 == until % 900000 == 0
        and first % 86400000 <= 84600000,
        MODE,
    )
    validate_routes(m, docs["model.json"])
    if m["runtime"] == DYNAMIC:
        require(
            m["target_policy"] == offer.get("targetPolicy", m["target_policy"]),
            "索引与部署包目标范围不一致",
        )
    training = m["training"]
    issued = m.get("transfer", training)
    if m["runtime"] == ROUTED:
        require(
            issued["frozen_ms"] == frozen
            and issued["first_target"] == first
            and issued["until"] == until,
            MODE,
        )
    require(
        mature == training["latest_mature_label_ms"]
        and (
            training["frozen_ms"] == frozen
            if m["runtime"] == SINGLE
            else mature < training["frozen_ms"] <= frozen
        )
        and (
            training["first_target_ms"] == first
            if m["runtime"] == SINGLE
            else training["frozen_ms"] < training["first_target_ms"] <= first
        )
        and until == training["end_exclusive_ms"],
        MODE,
    )
    month = datetime.fromtimestamp(first // 1000, UTC)
    require(
        datetime.fromtimestamp((until - 1) // 1000, UTC).strftime("%Y-%m")
        == month.strftime("%Y-%m")
        and set(docs["model.json"]["A"]) == {month.strftime("%Y-%m")}
        and mature < int(month.replace(day=1, hour=0, minute=0, second=0).timestamp()) * 1000,
        MODE,
    )
    model = docs["model.json"]
    if m["runtime"] == ROUTED:
        model = {k: v for k, v in model.items() if k not in ("routes", "expires")}
    _architecture(model)
    return docs, {
        "runtime": m["runtime"],
        "routes": m.get("routes"),
        "openUniverse": m["runtime"] == DYNAMIC,
        "horizon": m["horizon_seconds"],
        "first": first,
        "until": until,
        "frozen": frozen,
        "build": m["build"],
        "verified": len(verify(docs)),
    }


def batch_clock(snapshot):
    """只接受宿主传递的同机单调轴锚点。包内时间或请求内时间不能作为当前时间。"""
    import time

    from autosali.okx.demo_clock import Anchor, ExchangeTime

    fields(snapshot, "midpoint", "server", "offset", "rtt")
    require(all(type(x) is int for x in snapshot.values()), "校时锚点字段不符")
    anchor = Anchor(**snapshot)
    require(0 <= anchor.rtt <= 2000 and abs(anchor.offset) < 30000, "校时锚点超界")

    def invalid(code, **_):
        return ValueError(code)

    clock = ExchangeTime(lambda: time.time_ns() // 1_000_000, invalid)
    clock.anchor = anchor
    clock.valid = True
    clock.now()
    return clock


def issue(docs, request, digest, *, preview=False, prefix_state=None, catalog=None, clock=None):
    import time

    from .historical import Replay

    m = docs["manifest.json"]
    t = request["target_start_ms"]
    now = clock.now if clock is not None else lambda: time.time_ns() // 1000000
    uncertainty = clock.anchor.uncertainty if clock is not None else 0
    started = now()
    begin = time.monotonic_ns()
    require(
        m.get("runtime") in READERS
        and type(t) is int
        and m["frozen_ms"] < started - uncertainty
        and started + uncertainty < t < m["valid_until_ms"]
        and request["continuation"] is False,
        MODE,
    )
    if preview:
        require(
            m["frozen_ms"] <= request["as_of_ms"] <= started and t - MINUTE <= request["as_of_ms"],
            MODE,
        )
    else:
        require(t >= m["valid_from_ms"] and t - 5000 <= started - uncertainty, MODE)
    if m["runtime"] == DYNAMIC and not preview:
        require(catalog and prefix_state is not None, "动态部署缺少宿主核实的行情快照")
        require(
            started - 900000 <= catalog["received"] <= t - 10000
            and re.fullmatch("[a-f0-9]{64}", catalog["digest"]),
            "合约快照过期或迟到",
        )
    result = Replay(docs).predict(request, preview=preview, prefix_state=prefix_state)
    finish = now()
    require(
        started <= finish
        and finish + uncertainty < t
        and abs(finish - started - (time.monotonic_ns() - begin) / 1e6) < 250,
        MODE,
    )
    result.update(simulated_clock=False, issued_at_ms=finish, zip_sha256=digest)
    if catalog is not None:
        require(finish - 900000 <= catalog["received"], "合约快照过期")
        result["catalog_sha256"] = catalog["digest"]
    if preview:
        result.update(scope="public-preview-only")
    else:
        result.update(
            scope="okx-demo-prediction",
            demo_input=True,
            inference_started_ms=started,
            receipt_deadline_exclusive_ms=t,
            model_frozen_ms=m["frozen_ms"],
        )
    return result
