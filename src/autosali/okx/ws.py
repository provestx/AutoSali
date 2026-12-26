"""模拟站 WebSocket 会话。任何订阅失败或重连都会丢弃本轮就绪资格。"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Literal

from websockets.asyncio.client import connect

from .wire import DemoKeys, Rejected, check_environment, check_symbol

Service = Literal["public", "business", "private"]
ENDPOINTS = {k: f"wss://wspap.okx.com/ws/v5/{k}" for k in ("public", "business", "private")}
MARKET_CHANNELS = {"public": ("mark-price", "books5"), "business": ("candle1H", "candle5m")}


class DirectConnection(connect):
    def process_redirect(self, exc):
        return exc


def socket(service: Service):
    check_environment()
    if service not in ENDPOINTS:
        raise Rejected("模拟 WebSocket 服务无效")
    # 独立关闭协议层日志，尤其不能记录登录帧和持仓推送。
    quiet = logging.getLogger("autosali.ws")
    quiet.disabled = True
    return DirectConnection(
        ENDPOINTS[service],
        open_timeout=10,
        close_timeout=3,
        ping_interval=None,
        max_size=2**20,
        logger=quiet,
    )


def subscriptions(service: Service, symbols: tuple[str, ...]) -> list[dict]:
    if service == "private":
        return [
            {"channel": "orders", "instType": "ANY"},
            {"channel": "positions", "instType": "ANY"},
            {"channel": "account"},
        ]
    if service not in MARKET_CHANNELS or not symbols:
        raise Rejected("缺少行情订阅目标")
    return [
        {"channel": channel, "instId": check_symbol(s)}
        for s in sorted(set(symbols))
        for channel in MARKET_CHANNELS[service]
    ]


async def receive(ws, idle=15, pong=8) -> dict:
    try:
        raw = await asyncio.wait_for(ws.recv(), idle)
    except TimeoutError:
        await ws.send("ping")
        async with asyncio.timeout(pong):
            raw = await ws.recv()
        if raw == "pong":
            return {}
        # 行情可能早于 pong 到达，仍须交付行情。
    if raw == "pong":
        return {}
    data = json.loads(raw)
    if (
        not isinstance(data, dict)
        or not data
        or data.get("event") in ("error", "notice", "channel-conn-count-error")
    ):
        raise Rejected("WebSocket 服务异常或订阅被拒绝")
    return data


async def login(ws, keys: DemoKeys, server_ms: int) -> None:
    check_environment()
    stamp = str(server_ms // 1000)
    await ws.send(
        json.dumps(
            {
                "op": "login",
                "args": [
                    {
                        "apiKey": keys.key,
                        "passphrase": keys.passphrase,
                        "timestamp": stamp,
                        "sign": keys.signature(stamp, b"/users/self/verify"),
                    }
                ],
            }
        )
    )
    async with asyncio.timeout(10):
        ack = await receive(ws)
    if ack.get("event") != "login" or ack.get("code") != "0":
        raise Rejected("模拟 WebSocket 身份验证失败")


def key(arg: dict) -> tuple:
    if not isinstance(arg, dict):
        raise Rejected("频道标识无效")
    return arg.get("channel"), arg.get("instId"), arg.get("instType")


async def subscribed(ws, args: list[dict]) -> AsyncIterator[dict | None]:
    """先缓存提前到达的业务消息，全部确认后用 None 通知调用方开始补缺或对账。"""
    expected = {key(arg) for arg in args}
    if not expected:
        raise Rejected("订阅清单为空")
    pending = expected.copy()
    request = json.dumps({"op": "subscribe", "args": args}, separators=(",", ":"))
    if len(request.encode()) > 64000:
        raise Rejected("订阅参数过长")
    await ws.send(request)
    early = []
    deadline = asyncio.get_running_loop().time() + 15
    while True:
        async with asyncio.timeout_at(deadline if pending else None):
            data = await receive(ws)
        if not data or data.get("event") == "channel-conn-count":
            continue
        source = key(data.get("arg"))
        if source not in expected:
            raise Rejected("推送合约或频道与订阅不符")
        if data.get("event") == "subscribe":
            if data.get("code", "0") != "0":
                raise Rejected("订阅失败")
            if source in pending:
                pending.remove(source)
                if not pending:
                    yield None
                    for event in early:
                        yield event
                    early.clear()
        elif "event" in data or not isinstance(data.get("data"), list):
            raise Rejected("无法识别的 WebSocket 事件")
        elif pending:
            if len(early) >= 2048:
                raise Rejected("订阅确认前缓存溢出")
            early.append(data)
        else:
            yield data
