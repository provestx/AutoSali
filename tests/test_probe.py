import httpx
import pytest

from autosali.cli import main, probe


def test_public_only():
    paths = []

    def send(req):
        assert (
            req.method == "GET" and req.url.host == "openapi.okx.com" and req.url.scheme == "https"
        )
        assert req.headers["x-simulated-trading"] == "1"
        assert not any(k.startswith("ok-access-") for k in req.headers)
        paths.append(req.url.raw_path)
        swap = {
            "instType": "SWAP",
            "instCategory": "1",
            "ctType": "linear",
            "ctMult": "1",
            "ruleType": "normal",
            "settleCcy": "USDT",
            "state": "live",
            "expTime": "",
            "instId": "BTC-USDT-SWAP",
            "ctValCcy": "BTC",
            "ctVal": "0.01",
            "lotSz": "0.1",
            "minSz": "0.1",
            "tickSz": "0.01",
            "lever": "100",
            "listTime": "100",
        }
        rows = (
            [{"ts": "1000"}]
            if len(paths) == 1
            else [
                swap,
                dict(swap, instId="A-USDT-SWAP", ctValCcy="A", instCategory="3"),
                dict(swap, instId="B-USDT-SWAP", ctValCcy="B", expTime="1200"),
                dict(swap, instId="C-USDT-SWAP", ctValCcy="C", state="suspend"),
                dict(swap, instId="D-USDT-SWAP", ctValCcy="D", tickSz="0"),
            ]
        )
        return httpx.Response(200, json={"code": "0", "data": rows})

    with httpx.Client(transport=httpx.MockTransport(send)) as client:
        assert probe(client)["公开合约初筛数"] == 1
    assert paths == [b"/api/v5/public/time", b"/api/v5/public/instruments?instType=SWAP"]


@pytest.mark.parametrize(
    "code,payload",
    [(302, {}), (403, {}), (200, {"code": "50101"}), (200, {"code": "0", "data": []})],
)
def test_reject_invalid_response(code, payload):
    def send(req):
        return httpx.Response(code, json=payload, headers={"Location": "https://example.invalid/"})

    with (
        httpx.Client(transport=httpx.MockTransport(send)) as client,
        pytest.raises((ValueError, httpx.HTTPStatusError)),
    ):
        probe(client)


def test_live_rejected(monkeypatch):
    monkeypatch.setenv("AUTOSALI_ENV", "live")
    monkeypatch.setattr("sys.argv", ["autosali", "probe"])
    assert main() == 2
