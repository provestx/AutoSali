import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import Mock

import httpx
import pytest

from autosali.okx.account import ALGO_TYPES
from autosali.okx.reconcile import reconcile
from autosali.okx.wire import DemoKeys, Endpoint, Reader, Rejected, now_ms
from autosali.okx.ws import subscriptions


class PrivateStream:
    def __init__(self, change):
        self.change = change
        self.queue = asyncio.Queue()
        self.requests = []

    async def send(self, line):
        request = json.loads(line)
        self.requests.append(request["op"])
        if request["op"] == "login":
            await self.queue.put({"code": "0", "event": "login"})
        else:
            assert request["op"] == "subscribe" and request["args"] == subscriptions("private", ())
            funds = {"details": [{"ccy": "USDT", "eq": "100", "availBal": "99", "uTime": "1"}]}
            await self.queue.put({"arg": {"channel": "account"}, "data": [funds]})
            if self.change:
                await self.queue.put(
                    {
                        "arg": request["args"][0],
                        "data": [{"instId": "BTC-USDT-SWAP", "ordId": "555", "tradeId": "5"}],
                    }
                )
            for arg in request["args"]:
                await self.queue.put({"event": "subscribe", "arg": arg})
            await self.queue.put({"arg": request["args"][1], "data": []})

    async def recv(self):
        return json.dumps(await self.queue.get())


@pytest.mark.parametrize("case", ["clean", "change", "mismatch", "exposure", "pending", "fees"])
async def test_authenticated_read_only_sequence(monkeypatch, case):
    ws = PrivateStream(case == "change")

    @asynccontextmanager
    async def connection(name):
        assert name == "private"
        yield ws

    monkeypatch.setattr("autosali.okx.reconcile.socket", connection)
    checked = []

    def reply(req):
        endpoint = Endpoint(req.url.path.removeprefix("/api/v5/"))
        assert req.method == "GET" and req.headers["x-simulated-trading"] == "1"
        assert ("ok-access-sign" in req.headers) == endpoint.private
        assert endpoint in {Endpoint.TIME, Endpoint.CONFIG} or ws.requests == ["login", "subscribe"]
        rows = []
        if endpoint == Endpoint.TIME:
            rows = [{"ts": str(now_ms())}]
        elif endpoint == Endpoint.CONFIG:
            rows = [
                {
                    "uid": "45",
                    "mainUid": "46",
                    "type": "1",
                    "roleType": "0",
                    "acctLv": "2",
                    "autoLoan": False,
                    "posMode": "net_mode",
                    "perm": "read_only",
                }
            ]
        elif endpoint == Endpoint.BALANCE:
            rows = [
                {
                    "details": [
                        {
                            "ccy": "USDT",
                            "eq": "100",
                            "availBal": "20" if case == "mismatch" else "99",
                            "uTime": "1",
                        }
                    ]
                }
            ]
        elif endpoint == Endpoint.POSITIONS and case == "exposure":
            rows = [
                {"instId": "BTC-USDT-SWAP", "pos": "1", "mgnMode": "isolated", "posSide": "net"}
            ]
        elif endpoint == Endpoint.ALGOS:
            checked.append(req.url.params["ordType"])
            if case == "pending":
                rows = [{"algoId": "31"}]
        elif endpoint == Endpoint.FILLS and case == "fees":
            rows = [
                {
                    "billId": "22",
                    "tradeId": "1",
                    "ordId": "33",
                    "instId": "BTC-USDT-SWAP",
                    "fillSz": "1",
                    "fillPx": "123",
                }
            ]
        return httpx.Response(200, json={"code": "0", "data": rows})

    with httpx.Client(transport=httpx.MockTransport(reply)) as c:
        result = await reconcile(Reader(c, DemoKeys("45", "fake-id", "fake-secret", "fake-phrase")))
    assert result["待核实"] == (case != "clean")
    assert result["下单"] == "禁止"
    assert checked == list(ALGO_TYPES)
    assert "fake-" not in json.dumps(result)


async def test_private_does_not_proceed_after_identity_failure(monkeypatch):
    socket = Mock(side_effect=AssertionError)
    monkeypatch.setattr("autosali.okx.reconcile.socket", socket)

    def send(req):
        if req.url.path.endswith("/time"):
            return httpx.Response(200, json={"code": "0", "data": [{"ts": str(now_ms())}]})
        return httpx.Response(200, json={"code": "50101", "msg": "sensitive"})

    with httpx.Client(transport=httpx.MockTransport(send)) as c, pytest.raises(Rejected) as err:
        await reconcile(Reader(c, DemoKeys("1", "id", "secret", "phrase")))
    assert not socket.called and "sensitive" not in str(err.value)
