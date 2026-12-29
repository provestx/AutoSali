"""使用隔离的历史回报走正式保护成交读取。没有任何网络写入。"""

from unittest import TestCase
from unittest.mock import patch

import httpx

from autosali.okx.demo import DemoAPI, DemoError
from autosali.okx.wire import DemoKeys, Endpoint

NOW = 1800000000000


class ProtectionHistory(TestCase):
    def setUp(self):
        self.api = DemoAPI(
            DemoKeys("123", "fixture", "fixture", "fixture"),
            transport=httpx.MockTransport(lambda request: self.fail("不应访问网络")),
        )
        self.addCleanup(self.api.close)
        self.enterContext(patch.object(self.api, "_ready"))
        self.enterContext(patch.object(self.api._reader, "server_ms", return_value=NOW))
        self.enterContext(patch.object(self.api._reader, "get", side_effect=self.get))
        self.calls = []
        self.prepare("ALGO-USDT-SWAP")

    def prepare(self, symbol, net="-3"):
        self.calls.clear()
        self.held = {
            "instId": symbol,
            "clOrdId": "entry",
            "net": net,
            "backup": "9",
            "openedAt": NOW - 5000,
        }
        side = "buy" if net.startswith("-") else "sell"
        common = {
            "instType": "SWAP",
            "instId": symbol,
            "side": side,
            "tdMode": "isolated",
            "posSide": "net",
            "reduceOnly": "true",
        }
        self.stop = dict(
            **common,
            algoClOrdId="entry",
            algoId="221",
            state="effective",
            failCode="0",
            actualSide="sl",
            ordType="conditional",
            actualSz="3",
            slTriggerPxType="mark",
            slTriggerPx="9",
            slOrdPx="-1",
            triggerTime=str(NOW - 200),
            ordIdList=["222"],
        )
        self.order = dict(
            **common,
            ordId="222",
            algoId="221",
            ordType="market",
            state="filled",
            sz="3",
            accFillSz="3",
            uTime=str(NOW),
        )
        self.fills = [
            {
                "instType": "SWAP",
                "instId": symbol,
                "posSide": "net",
                "ordId": "222",
                "side": side,
                "fee": "-0.01",
                "feeCcy": "USDT",
                "tradeId": str(i),
                "billId": str(i),
                "fillPx": "9",
                "fillSz": str(i),
                "fillTime": str(NOW - 10),
            }
            for i in (1, 2)
        ]

    def get(self, route, **query):
        self.calls.append(route)
        if route == Endpoint.ALGO:
            self.assertEqual(query, {"algoClOrdId": "entry"})
            return [self.stop] if self.stop else []
        self.assertEqual(query["instId"], self.held["instId"])
        self.assertEqual(query["ordId"], "222")
        if route == Endpoint.ORDER:
            return [self.order] if self.order else []
        self.assertEqual(route, Endpoint.FILLS)
        return self.fills

    def check(self, code):
        with self.assertRaises(DemoError) as caught:
            self.api.protective_fills(self.held)
        self.assertEqual(caught.exception.diagnostic, "history_" + code)
        self.assertNotIn("PRIVATE", str(caught.exception))
        self.assertFalse(self.api._running)

    def test_two_symbols_and_signed_sides(self):
        for symbol, net in (("ALGO-USDT-SWAP", "-3"), ("ETH-USDT-SWAP", "3")):
            self.prepare(symbol, net)
            self.fills.append(self.fills[0].copy())
            order, fills = self.api.protective_fills(self.held)
            self.assertEqual(order["source"], "fixture")
            self.assertEqual(order["instId"], symbol)
            self.assertEqual(len(fills), 2)
            self.assertEqual(self.calls, [Endpoint.ALGO, Endpoint.ORDER, Endpoint.FILLS])
            self.assertFalse(self.api._running)

    def test_absence_is_not_execution(self):
        for target in ("stop", "order", "fills"):
            self.prepare("ETH-USDT-SWAP")
            getattr(self, target).clear()
            self.check(target + "_missing")

    def test_stop_conflicts_never_consume_children(self):
        for key, value, code in (
            ("state", "canceled", "canceled"),
            ("state", "order_failed", "failed"),
            ("state", "live", "pending"),
            ("state", "partially_effective", "pending"),
            ("state", "PRIVATE", "state"),
            ("failCode", "51008", "failcode"),
            ("actualSz", "2", "size"),
            ("actualSide", "tp", "stop_actualside"),
            ("slTriggerPx", "10", "price"),
            ("instId", "PRIVATE", "stop_instid"),
            ("triggerTime", str(NOW + 1), "trigger"),
            ("algoClOrdId", "wrong", "stop_algoclordid"),
            ("ordIdList", ["222", "223"], "children"),
            ("ordId", "333", "child_conflict"),
            ("reduceOnly", "false", "stop_reduceonly"),
        ):
            with self.subTest(key=key, code=code):
                self.prepare("ETH-USDT-SWAP")
                self.stop[key] = value
                self.check(code)
                self.assertEqual(self.calls, [Endpoint.ALGO])

    def test_legacy_id_requires_both_directions(self):
        self.stop.update(ordIdList=[], ordId="222")
        self.order["algoId"] = ""
        self.check("parent")
        self.order["algoId"] = "221"
        self.assertEqual(len(self.api.protective_fills(self.held)[1]), 2)

    def test_child_and_trade_proofs(self):
        for key, value, code in (
            ("state", "live", "order_state"),
            ("accFillSz", "2", "filled"),
            ("side", "sell", "order_side"),
            ("algoId", "991", "parent"),
            ("reduceOnly", "false", "order_reduceonly"),
            ("ordId", "889", "order_ordid"),
            ("uTime", str(NOW - 300), "updated"),
        ):
            self.prepare("ALGO-USDT-SWAP")
            self.order[key] = value
            self.check(code)
        for key, value, code in (
            ("fillSz", "1.1", "total"),
            ("fillTime", str(NOW + 1), "fill_time"),
            ("clOrdId", "bad", "fill_client"),
            ("side", "sell", "fill_side"),
        ):
            self.prepare("ETH-USDT-SWAP")
            self.fills[0][key] = value
            self.check(code)
