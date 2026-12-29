"""界面请求走真实本机套接字，权益与来源字段全部为隔离测试库内的构造数据。"""

import itertools

import pytest
from psycopg.types.json import Jsonb
from test_demo_control import socket

from autosali.control import demo_equity as chart
from autosali.control.demo import DemoController
from autosali.settings import Rejected

T = 1_800_000_000_000
DAY = 86_400_000
START = T - DAY
REQ = {
    "op": "demoEquity",
    "sessionId": "only-this-run",
    "startedAt": START,
    "through": T,
    "minutes": 1440,
}
VIEW = {
    "verified": True,
    "source": "okx_demo",
    "account": {"source": "okx_demo", "equity": "100.20"},
    "startedAt": START,
    "sessionId": REQ["sessionId"],
    "series": [{"at": T, "equity": "100.20"}],
}


@pytest.mark.parametrize("minutes", chart.MINUTES)
def test_true_windows_not_sample_counts(minutes):
    lower = T - minutes * 60_000
    data = [(lower - 1, "0"), (lower, "1"), (T - 1000, "2"), (T, "3"), (T, "4"), (T + 1, "5")]
    result = chart.reduce_history(data, dict(REQ, minutes=minutes), "4")
    assert result["sampleCount"] == 3
    assert result["points"] == [
        {"at": lower, "equity": "1", "segment": 0},
        {"at": T - 1000, "equity": "2", "segment": 1},
        {"at": T, "equity": "4", "segment": 1},
    ]


def test_preserve_exact_extrema_and_original_gaps_over_a_day():
    high = "12345.11111111111111111111"
    low = "12345.11111111111111111109"
    values = {5: low, 10: high}
    rows = [
        (START + i * 5000, values.get(i, "12345.11111111111111111110"))
        for i in range(DAY // 5000 + 1)
        if i not in (301, 302, 303)
    ]
    result = chart.reduce_history(rows, REQ, rows[-1][1])
    points = result["points"]
    assert result["sampleCount"] == len(rows) == 17_278
    assert len(points) <= 576
    assert points[0]["at"] == START and points[-1]["at"] == T
    assert [p["equity"] for p in points[1:3]] == [low, high]
    assert all(p["segment"] == int(p["at"] >= START + 304 * 5000) for p in points)
    assert all(a["at"] < b["at"] for a, b in itertools.pairwise(points))


@pytest.mark.parametrize(
    "data",
    [
        [],
        [(T - 1, "4")],
        [(T, "5")],
        [(T, "4"), (T - 1, "3")],
        [(T - 1, "nan"), (T, "4")],
        [(T - 1, 3.2), (T, "4")],
        [(None, "0"), (T, "4")],
    ],
)
def test_missing_malformed_or_inconsistent_records_fail_closed(data):
    with pytest.raises(Rejected):
        chart.reduce_history(data, REQ, "4")


@pytest.mark.parametrize(
    "extra",
    [
        {"source": "fixture"},
        {"account": {"source": "fixture"}},
        {"verified": False},
        {"account": None},
        {"startedAt": START + 1},
        {"sessionId": "old"},
        {"series": []},
    ],
)
def test_only_current_verified_source(extra):
    with pytest.raises(Rejected):
        chart.anchor(REQ, VIEW | extra)


@pytest.mark.postgres
async def test_session_chart_from_managed_socket(pg_db, tmp_path, monkeypatch):
    conn, _, _ = pg_db
    base = {
        "kind": "account",
        "source": "okx_demo",
        "sessionId": REQ["sessionId"],
        "startedAt": START,
        "sampledAt": T - 1,
        "equity": "777",
    }
    rows = [
        (START + 20, Jsonb(dict(base, sampledAt=START, equity="99"))),
        (T, Jsonb(dict(base, source="fixture"))),
        (T, Jsonb(dict(base, sessionId="other"))),
        (T, Jsonb(dict(base, startedAt=START - 1))),
        (T, Jsonb(dict(base, kind="order"))),
        (T + 10, Jsonb(dict(base, sampledAt=T, equity="100.20"))),
    ]
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO snapshots(at_ms,category,payload) VALUES (%s,'demo_events',%s)", rows
        )
    async with socket(pg_db, tmp_path, monkeypatch) as request:
        assert not (await request(**REQ))["ok"]
        # 注入已核验状态以测试读取路径，不建立交易所连接。
        monkeypatch.setattr(DemoController, "snapshot", lambda self: VIEW)
        for bad in (
            {"minutes": 59},
            {"minutes": True},
            {"through": T + 1},
            {"startedAt": START - 1},
            {"sessionId": "other"},
            {"confirmed": True},
        ):
            assert not (await request(**(REQ | bad)))["ok"]
        reply = await request(**REQ)
        assert reply["ok"], reply
        assert reply["history"]["points"] == [
            {"at": START, "equity": "99", "segment": 0},
            {"at": T, "equity": "100.20", "segment": 1},
        ]
        assert (await request(**dict(REQ, minutes=60)))["history"]["sampleCount"] == 1
        views = iter([VIEW, dict(VIEW, verified=False)])
        monkeypatch.setattr(DemoController, "snapshot", lambda self: next(views))
        assert not (await request(**REQ))["ok"]
    assert conn.execute("SELECT count(*) FROM snapshots WHERE category='demo_events'").fetchone()[
        0
    ] == len(rows)
