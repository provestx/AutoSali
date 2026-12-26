import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import Mock

import pytest

from autosali.feed import Feed, consume
from autosali.market import HOUR
from autosali.okx.wire import DemoKeys, Rejected
from autosali.okx.ws import DirectConnection, login, receive, subscribed, subscriptions

BTC = "BTC-USDT-SWAP"
ARGS = subscriptions("business", (BTC,))


class Stream:
    def __init__(self, *messages):
        self.messages = asyncio.Queue()
        self.sent = []
        for m in messages:
            self.messages.put_nowait(m)

    async def send(self, frame):
        self.sent.append(frame)

    async def recv(self):
        m = await self.messages.get()
        if isinstance(m, Exception):
            raise m
        return json.dumps(m) if isinstance(m, dict) else m


def ack(arg):
    return {"event": "subscribe", "arg": arg}


def push(confirm="0"):
    return {"arg": ARGS[0], "data": [[str(HOUR), "2", "2", "1", "1", "1", "3", "4", confirm]]}


async def test_data_before_subscribe_ack():
    ws = Stream(push(), ack(ARGS[1]), ack(ARGS[0]), ack(ARGS[1]), push("1"))
    it = subscribed(ws, ARGS)
    assert await anext(it) is None
    assert await anext(it) == push()
    assert await anext(it) == push("1")
    await it.aclose()


@pytest.mark.parametrize(
    "message",
    [
        {"event": "error"},
        {"event": "notice"},
        {"event": "subscribe", "arg": {"channel": "bad"}},
        {"arg": ARGS[0], "data": {}},
    ],
)
async def test_wrong_subscription(message):
    with pytest.raises(Rejected):
        await anext(subscribed(Stream(message), ARGS))


async def test_ws_heartbeat():
    ws = Stream(TimeoutError(), "pong")
    assert await receive(ws) == {} and ws.sent == ["ping"]
    with pytest.raises(TimeoutError):
        await receive(Stream(TimeoutError()), pong=0.001)
    err = ValueError()
    assert DirectConnection.process_redirect(None, err) is err


async def test_login_and_rejection():
    ws = Stream({"event": "login", "code": "0"}, {"event": "error", "msg": "secret"})
    keys = DemoKeys("18", "test", "example", "example")
    await login(ws, keys, 1798296000123)
    arg = json.loads(ws.sent[0])["args"][0]
    assert arg["timestamp"] == "1798296000" and arg["sign"] == keys.signature(
        arg["timestamp"], b"/users/self/verify"
    )
    with pytest.raises(Rejected) as error:
        await login(ws, keys, 1798296000123)
    assert "secret" not in str(error.value)


async def test_disconnect_resubscribe_and_no_early_write(monkeypatch):
    store = Mock()
    store.write.return_value = 1
    feed = Feed(store, (BTC,))
    signal = asyncio.Event()
    pause = asyncio.Event()

    async def delay(_):
        pause.set()

    monkeypatch.setattr("autosali.feed.asyncio.sleep", delay)
    sessions = iter(
        [
            Stream(ack(ARGS[1]), ack(ARGS[0]), push(), OSError()),
            Stream(push("1"), ack(ARGS[0]), ack(ARGS[1])),
        ]
    )

    @asynccontextmanager
    async def connect(service):
        yield next(sessions)

    task = asyncio.create_task(consume(feed, "business", signal, connect=connect))
    try:
        async with asyncio.timeout(3):
            await pause.wait()
            while not feed.closed:
                await asyncio.to_thread(lambda: None)
        assert feed.generations["business"] == 2 and feed.faults == 1
        assert store.write.call_count == 1 and feed.closed == 1
        assert feed.missing is None and signal.is_set()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_mark_stagnation_different_from_quiet_candles(monkeypatch):
    feed = Feed(Mock(), (BTC,))
    feed.connected = {"public", "business"}
    feed.missing = 0
    now = 1700000000000
    for channel in ("books5", "candle1H", "candle5m"):
        feed.last_seen[channel, BTC] = now - 90000
    mark = {"channel": "mark-price", "instId": BTC}

    def price(t):
        return {
            "arg": mark,
            "data": [{"instId": BTC, "instType": "SWAP", "ts": str(t), "markPx": "999"}],
        }

    await feed.handle(price(now), now)
    monkeypatch.setattr("autosali.feed.now_ms", lambda: now + 10000)
    assert feed.summary()["行情检查"] == "已收到全部频道"
    monkeypatch.setattr("autosali.feed.now_ms", lambda: now + 30001)
    assert feed.summary()["标记价停更"] == [BTC]
    await feed.handle(price(now - 1), now + 30002)
    assert feed.summary()["行情检查"] == "待核实"
    await feed.handle(price(now + 30001), now + 30001)
    assert feed.summary()["标记价停更"] == []
    feed.reset("public")
    assert not feed.marks and feed.summary()["行情检查"] == "待核实"
