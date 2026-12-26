import zipfile

import httpx
import pytest

from autosali.market import DAY, FIVE, HOUR
from autosali.okx.wire import Reader, Rejected
from autosali.research.files import Daily, fetch, inventory

START = 1795536000000


def record(module="2"):
    name = "candlesticks" if module == "2" else "fundingrates"
    folder = "candlesticks" if module == "2" else "swaprates"
    fname = f"allswap-{name}-2026-11-25.zip"
    return Daily(
        module,
        START,
        fname,
        f"https://static.okx.com/cdn/okex/traderecords/{folder}/daily/20261125/{fname}?v=1000",
    )


def test_official_only_and_daily_window(tmp_path):
    def send(req):
        assert req.headers["x-simulated-trading"] == "1"
        p = req.url.params
        assert int(p["end"]) == START + DAY - 1 and p["instFamilyList"] == "ANY"
        file = record(p["module"])
        row = {"filename": file.filename, "url": file.url, "dateTs": str(START)}
        return httpx.Response(
            200,
            json={
                "code": "0",
                "data": [
                    {
                        "dateAggrType": "daily",
                        "details": [{"instType": "SWAP", "groupDetails": [row]}],
                    }
                ],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(send)) as c:
        files = inventory(Reader(c), START, START + DAY)
        assert files == [record(), record("3")]
        with pytest.raises(Rejected):
            inventory(Reader(c), START, START + HOUR)
        item = files[0]
        with pytest.raises(Rejected):
            Daily(
                "2",
                START,
                item.filename,
                item.url.replace("static.okx.com", "static.okx.com.invalid"),
            )
        with zipfile.ZipFile(tmp_path / item.filename, "w") as z:
            z.writestr("../bad", "")
        with pytest.raises(Rejected):
            fetch(c, tmp_path, item)


def test_archive_precision_and_missing():
    pl = pytest.importorskip("polars")
    from autosali.research.prepare import COLUMNS, aggregate, normalize

    rows = {
        "instrument_name": ["PNUT-USDT-SWAP"] * 6,
        **{k: ["0.123456789123"] * 6 for k in COLUMNS},
        "open_time": [str(START + 60000 * i) for i in range(6)],
        "confirm": ["1"] * 6,
    }
    frame = normalize(pl.DataFrame(rows), record())
    assert aggregate(frame, FIVE).height == 1
    assert not aggregate(frame, HOUR).height
    rows["confirm"][2] = "0"
    assert not aggregate(normalize(pl.DataFrame(rows), record()), FIVE).height
    rates = {
        "instrument_name": ["PNUT-USDT-SWAP"] * 2,
        "funding_rate": ["1.234567891E-9", "None"],
        "funding_time": [str(START), str(START + HOUR)],
    }
    result = normalize(pl.DataFrame(rates), record("3"))
    assert str(result["funding_rate"][0]) == "1.234567891E-9" and result["funding_rate"][1] is None
    rates["funding_time"][1] = str(START + DAY)
    with pytest.raises(Rejected):
        normalize(pl.DataFrame(rates), record("3"))
