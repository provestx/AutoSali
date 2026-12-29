"""独立历史通道的固定能力。拒绝任何实时用途、不同架构、不同输入顺序和不明资料区间。"""

import re
from datetime import UTC, datetime, timedelta

from .historical import verify
from .payload import MODEL_FILES, decode, fields, require, sha, trusted, unpack, version
from .research_replay import BAD, BTC, HEADS, MODEL, _estimate, _vector, finite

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


def validate(raw, offer):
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
