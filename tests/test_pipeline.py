import json
import zipfile
from decimal import Decimal as D
from unittest.mock import Mock

import pytest

from autosali.market import DAY, HOUR
from autosali.okx.wire import Rejected
from autosali.research.files import Daily, download


def day_item(module):
    m = "candlesticks" if module == "2" else "fundingrates"
    name = f"allswap-{m}-2026-11-25.zip"
    folder = "candlesticks" if module == "2" else "swaprates"
    return Daily(
        module,
        1795536000000,
        name,
        f"https://static.okx.com/cdn/okex/traderecords/{folder}/daily/20261125/{name}",
    )


def test_fetch_preparation_and_tamper(tmp_path, monkeypatch):
    pytest.importorskip("polars")
    from autosali.research.prepare import prepare

    c, f = day_item("2"), day_item("3")

    def write(file, content):
        with zipfile.ZipFile(tmp_path / file.filename, "w") as z:
            z.writestr(file.filename[:-4] + ".csv", content)

    col = "instrument_name,open,high,low,close,vol,vol_ccy,vol_quote,open_time,confirm\n"
    write(
        c,
        col
        + "".join(
            f"BTC-USDT-SWAP,100,100,99,100,2,2,200,{c.start + 60000 * i},1\n" for i in range(120)
        ),
    )
    write(f, f"instrument_name,funding_rate,funding_time\nBTC-USDT-SWAP,0.0001,{c.start}\n")
    monkeypatch.setattr("autosali.research.files.inventory", lambda *a: [c, f])
    manifest = download(tmp_path, c.start, c.start + DAY)
    assert not manifest["missing"]
    rows = prepare(tmp_path)
    assert rows["分钟线"] == 120 and rows["小时线"] == 2 and rows["五分钟线"] == 24
    write(c, "oops")
    with pytest.raises(Rejected, match="摘要"):
        prepare(tmp_path)


def test_end_to_end_small_freeze(tmp_path, monkeypatch):
    pl = pytest.importorskip("polars")
    from autosali.control.views import research
    from autosali.control.worker import run
    from autosali.research import dataset, suite

    root = tmp_path / "history"
    folder = root / "parquet"
    folder.mkdir(parents=True)
    start = 1795536000000
    stop = start + 41 * DAY
    entries = [
        {"module": m, "filename": f"{m}-{t}", "digest": "fixture", "start": t}
        for m in ("2", "3")
        for t in range(start, stop, DAY)
    ]
    manifest = {"start": start, "end": stop, "files": entries, "missing": []}
    (root / "manifest.json").write_text(json.dumps(manifest))

    def candles(step):
        return pl.DataFrame(
            {
                "symbol": ["BTC-USDT-SWAP"],
                "ms": [step],
                "open": [D(90)],
                "high": [D(102)],
                "low": [D(89)],
                "close": [D(100)],
                "vol": [D("0.01")],
                "vol_ccy": [D("0.001")],
                "vol_quote": [D(10)],
            }
        )

    def read(_, t, bar):
        if bar == "rates":
            return pl.DataFrame(
                {"symbol": ["BTC-USDT-SWAP"], "ms": [t], "funding_rate": [D(".0001")]}
            )
        return candles(t)

    monkeypatch.setattr(dataset, "_read", read)
    output = tmp_path / "reports"
    with pytest.raises(Rejected):
        suite.holdout(root, output)
    result = suite.train(root, output, extended=False)
    assert len(result["九组连续"]) == 9 and all(r["成交笔数"] == 0 for r in result["九组连续"])
    assert result["终点"] < stop
    view = research(output, "前段", 1)
    assert len(view["cases"]) == 9 and not view["ranks"]
    frozen = suite.holdout(root, output)
    assert frozen["起点"] == result["终点"] and frozen["终点"] == stop
    assert suite.encode(frozen) == suite.encode(suite.holdout(root, output))
    with pytest.raises(Rejected):
        suite.train(root, output)
    (output / "冻结.json").write_text("{}")
    with pytest.raises(Rejected):
        suite.holdout(root, output)
    params = {
        "score": 75,
        "group": "A1",
        "capBps": 10,
        "adds": 0,
        "refresh": 24,
        "confirmations": 2,
        "length": 168,
        "penalty": 20,
    }
    rows = run(root, params, False)
    assert len(rows) == 1 and rows[0]["终点"] == result["终点"]
    assert len(suite.variations()) >= 20


@pytest.mark.postgres
def test_survey_records_before_strategy(pg_db, monkeypatch):
    from autosali.store import database
    from autosali.survey import survey

    conn, dsn, schema = pg_db
    monkeypatch.setattr("autosali.survey.database", lambda dsn: database(dsn, schema=schema))
    now = 1795536000000
    symbol = "BTC-USDT-SWAP"
    reader = Mock()
    reader.sync.return_value = now
    reader.server_ms.return_value = now
    reader.get.side_effect = [
        [
            {
                "instId": symbol,
                "instType": "SWAP",
                "instCategory": "1",
                "ctType": "linear",
                "settleCcy": "USDT",
                "state": "live",
                "ruleType": "normal",
                "ctMult": "1",
                "ctValCcy": "BTC",
                "ctVal": "1",
                "tickSz": "0.1",
                "minSz": "1",
                "lotSz": "1",
                "lever": "10",
                "listTime": "123",
                "expTime": "",
            }
        ],
        [
            {
                "totalPage": "1",
                "details": [
                    {
                        "pTime": "100",
                        "url": "https://www.okx.com/help/example",
                        "title": "Delist XYZUSDT perpetual futures",
                        "annType": "announcements-delistings",
                    }
                ],
            }
        ],
        [
            [str(t), "100", "100", "99", "99", "1", "1", "99", "1"]
            for t in range(now - 7 * DAY, now, HOUR)
        ],
        [{"ts": str(now), "asks": [["101", "2", "0", "2"]], "bids": [["99", "1", "0", "1"]]}],
    ]
    monkeypatch.setattr("autosali.survey.DownloadReader", lambda *args: reader)
    result = survey(dsn)
    assert result["公开观察名单"] == [symbol] and result["空位"] == 29
    assert conn.execute("select count(*) from snapshots").fetchone()[0] == 3
    assert result["下单"] == "禁止"
