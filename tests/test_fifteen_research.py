"""本机控制套接字、隔离 PostgreSQL 和合成日志。无外部行情请求或账户操作。"""

import hashlib
import json
import os
from collections import Counter
from pathlib import Path

import pytest
import test_demo_api
from test_demo_control import socket
from test_demo_fifteen import BTC, Frozen, T
from test_demo_observe import REQ, insert
from test_fifteen_window import Window

from autosali import demo_fifteen as f
from autosali import demo_three_strategy as three
from autosali.control import demo_research as research
from autosali.market import HOUR
from autosali.settings import Rejected
from autosali.strategies.contract import encode, sha

exchange, keychain = test_demo_api.exchange, test_demo_api.keychain
DAY = T - f.STEP - 8 * HOUR
SESSION = {"sessionId": "synthetic900"}
DATE = {"dayStart": DAY}
START = T - 300000
LEGACY = {"horizon_seconds": 900, "experimentSha256": f.LEGACY, "modelDigest": Frozen.digest}


def identity(mode=f.DYNAMIC, budget=three.FULL):
    model = Frozen()
    record = f.Run(model, model.policy, 5, START, mode=mode, target_percent=budget).record(START)
    return dict(
        LEGACY,
        experimentSha256=f.CONTRACT,
        intentDigest=model.policy.digest,
        intentRecordDigest=sha(encode(record)),
        intentLimit=5,
        **record.get("options", {}),
    )


def history(db):
    info = identity()
    session = dict(
        info, kind="session", model=f.MODEL, startedAt=START, ruleVersion=Frozen.policy.version
    )
    account = dict(
        info,
        kind="account",
        source="okx_demo",
        equity="100",
        available="98",
        positions=[],
        portfolio={"limit": 5, "items": [], "verified": True},
        uid="private-sentinel",
    )
    insert(
        db,
        dict(session, state="running"),
        *[account] * 355,
        dict(session, state="finishing"),
        dict(session, state="ended"),
        start=START,
        source="local",
        sid=SESSION["sessionId"],
    )


def mixed(db):
    # 与上面的零预测场次同日。批次经真实 Run.step 签发，记录不同适用域的预测、意图、标签。
    w = Window(2)
    w.step(-35000, -4200)
    info = identity(f.STRICT, 15)
    rows = [dict(e, **info) for e in w.events]
    for row in rows:
        if row["instId"] == BTC:
            row.update(expectedReturnBps="1E-7", referencePx="1.23e-05")
    raw = next(e for e in rows if e["predictionKind"] == "fifteen_minute" and e["instId"] == BTC)
    extra = [
        dict(
            info,
            kind="forecast",
            predictionKind="fifteen_minute_label",
            instId=BTC,
            decisionId=raw["decisionId"],
            targetStart=T,
            targetEnd=T + f.STEP,
            availableAt=T + f.STEP,
            actualBps=1.25,
            actualUp=True,
        ),
        dict(
            info,
            kind="risk",
            reviewCode="renew",
            instId=BTC,
            reviewId=raw["decisionId"],
            previousExitAt=T,
            reviewedAt=T + 1,
            nextReviewAt=T + f.STEP,
        ),
        dict(
            info,
            kind="risk",
            slotMissed=True,
            targetStart=T + f.STEP,
            reason="参考行情未确认",
            marketCount=44,
            frozenCount=0,
            quotedCount=0,
            issueLeftMs=3000,
            inferredCount=0,
            quoteAttempts=3,
            referenceBlocked=44,
            pageFailures=0,
            referenceFailures=2,
            issueMs=0,
        ),
        dict(
            info,
            kind="risk",
            quoteMissing=1,
            targetStart=T + f.STEP * 2,
            reason="报价未核实",
            quoteAttempts=4,
        ),
    ]
    insert(
        db,
        dict(info, kind="session", model=f.MODEL, startedAt=START, state="running"),
        *rows,
        *extra,
        dict(info, kind="session", model=f.MODEL, startedAt=START, state="ended"),
        start=T + f.STEP,
        source="local",
        sid="other900",
    )
    for sid, fields in (
        ("legacy", LEGACY),
        ("initial", identity(None, 0)),
        ("legacy180", {"reviewSha256": three.REVIEW, "experimentSha256": three.CONTRACT}),
    ):
        insert(
            db, dict(fields, kind="session", state="ended"), source="local", sid=sid, start=T + 1
        )


async def pages(request, scope):
    cursor = {}
    while True:
        reply = await request(**REQ, **scope, export=cursor)
        assert reply["ok"], reply.get("message")
        yield reply
        page = reply["observation"]["export"]
        if page["before"] is None:
            break
        cursor = {k: page[k] for k in ("through", "before", "at")}


async def exported(request, scope, *, capture=None):
    replies = [result async for result in pages(request, scope)]
    blocks = [result["observation"]["export"] for result in replies]
    assert len({(p["at"], p["through"]) for p in blocks}) == 1
    records = []
    for p in blocks:
        body = "\n".join(p["lines"]) + "\n"
        assert hashlib.sha256(body.encode()).hexdigest() == p["sha256"]
        assert "private-sentinel" not in body and "synthetic900" not in body
        records.extend(json.loads(line) for line in p["lines"])
    assert blocks[0]["recordedCount"] == len({r["eventId"] for r in records}) == len(records)
    assert all(not r["a13Eligible"] and not r["independent"] for r in records)
    # 按需交给 Swift Core 做跨语言回归。只新建合成数据目录，不覆盖已有文件。
    if capture and (root := os.environ.get("AUTOSALI_SYNTHETIC_EXPORT_PAGES")):
        folder = Path(root) / capture
        folder.mkdir(parents=True, mode=0o700)
        for index, reply in enumerate(replies, 1):
            with (folder / f"{index:02d}.json").open("x", encoding="utf-8") as file:
                json.dump(reply, file, ensure_ascii=False)
    return records


@pytest.mark.postgres
async def test_ended_900_session_and_mixed_date(pg_db, tmp_path, monkeypatch, keychain):
    db = pg_db[0]
    history(db)
    async with socket(pg_db, tmp_path, monkeypatch) as request:
        session = await exported(request, SESSION, capture="session")
        assert Counter(e["kind"] for e in session) == {"session": 3, "account": 355}
        assert session[0]["state"] == "ended"
        assert all(e["intentLimit"] == 5 and e["reviewSha256"] == f.DYNAMIC for e in session)
        assert session == await exported(request, DATE)
        mixed(db)
        full = await exported(request, DATE, capture="day")
        other = await exported(request, {"sessionId": "other900"}, capture="forecast")
    assert len(full) == len(other) + 358 + 3 and {e["eventId"] for e in other} <= {
        e["eventId"] for e in full
    }
    forecasts = [e for e in other if e["kind"] == "forecast"]
    assert Counter(e["predictionKind"] for e in forecasts) == {
        "fifteen_minute": 2,
        "strategy_intent": 2,
        "fifteen_minute_label": 1,
    }
    assert len({e["decisionId"] for e in forecasts}) == 2
    micro = next(e for e in forecasts if e.get("mode") == "native")
    assert micro["expectedReturnBps"] == "0.0000001" and micro["referencePx"] == "0.0000123"
    assert {e["mode"] for e in forecasts if "mode" in e} == {"native", "extrapolated"}
    assert {e["intentAction"] for e in forecasts if "intentAction" in e} == {"enter"}
    assert next(e for e in other if e.get("slotMissed"))["referenceFailures"] == 2
    assert next(e for e in other if e.get("quoteMissing"))["quoteAttempts"] == 4
    assert "extensions" not in next(e for e in other if e.get("reviewCode"))


def project(row):
    return research.record(
        None, 1, T, {"kind": "risk", "sessionId": "sid", "source": "local", **row}, T
    )[0]


@pytest.mark.parametrize("mode", f.REVIEWS)
def test_supported_reviews_are_horizon_specific(mode):
    event = project(identity(mode, 0) | {"reviewCode": "flat", "instId": BTC})
    assert event["reviewSha256"] == mode and "extensions" not in event
    with pytest.raises(Rejected):
        project({"reviewSha256": mode, "experimentSha256": three.CONTRACT})
    with pytest.raises(Rejected):
        project(identity() | {"reviewSha256": three.DYNAMIC_REVIEW})


@pytest.mark.parametrize(
    "bad",
    [
        {"horizon_seconds": 180},
        {"modelDigest": "invalid"},
        {"intentRecordDigest": ""},
        {"intentLimit": True},
        {"intentLimit": 6},
        {"strategySha256": "a" * 64},
        {"reviewSha256": "a" * 64},
        {"experimentSha256": f.LEGACY},
        {"sizingSha256": three.SIZING},
        {"reviewCode": "renew", "extensions": 10},
        {"slotMissed": True, "targetStart": T, "issueMs": -1},
        {"quoteMissing": True, "targetStart": T},
        {"kind": "account", "portfolio": {"limit": 3, "items": [], "verified": True}},
    ],
)
def test_invalid_identity_or_counts_remain_rejected(bad):
    with pytest.raises(Rejected):
        project(identity() | bad)


def test_three_minute_review_still_requires_extension_count():
    with pytest.raises(Rejected):
        project({"reviewSha256": three.REVIEW, "reviewCode": "renew"})


def test_early_intent_without_optional_index_and_missing_label():
    w = Window(2)
    w.step(-35000, -4200)
    row = next(e for e in w.events if e["predictionKind"] == "strategy_intent")
    row.pop("forecastKeySha256")
    row.pop("signalCheck", None)
    event = project(row | identity(None, 0))
    assert event["intentAction"] == "enter"
    assert not {"forecastKeySha256", "reviewSha256", "notionalPercent"} & event.keys()
    missing = project(
        identity()
        | {
            "labelMissing": True,
            "instId": BTC,
            "targetStart": T,
            "targetEnd": T + f.STEP,
            "decisionId": "sensitive",
        }
    )
    assert missing["labelMissing"] and missing["instId"] == BTC and "sensitive" not in str(missing)


def test_forecast_origin_clocks_and_strategy_links_are_not_interchangeable():
    w = Window(2)
    w.step(-35000, -4200)
    row = next(
        e for e in w.events if e["predictionKind"] == "strategy_intent" and e["instId"] == BTC
    )
    row.update(identity())
    for bad in (
        {"environment": "live"},
        {"x-simulated-trading": "0"},
        {"mode": "extrapolated"},
        {"source": "okx_demo"},
        {"dataSource": "fixture"},
        {"modelDigest": "0" * 64},
        {"intentDigest": "0" * 64},
        {"forecastKeySha256": "0" * 64},
        {"issuedAt": T},
        {"generatedAt": T},
        {"observationFreeze": T},
        {"q50Bps": "NaN"},
        {"q05Bps": 99},
        {"probabilityUp": "-1E-15"},
        {"intent": row["intent"] | {"action": "add"}},
        {"intent": row["intent"] | {"symbol": "C-USDT-SWAP"}},
    ):
        with pytest.raises(Rejected):
            project(row | bad)
    clean = project(
        row
        | {
            "decisionSource": "sensitive",
            "secret": "sensitive",
            "intent": row["intent"] | {"secret": "sensitive"},
        }
    )
    assert "sensitive" not in str(clean) and "intent" not in clean
