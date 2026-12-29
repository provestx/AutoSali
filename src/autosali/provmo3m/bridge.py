"""从本机原有事件单向投影，任何研究记录都不回传到决策路径。"""

import hashlib
import math
import re
from collections import OrderedDict
from decimal import Decimal as D

from ..control.demo_research import reason
from ..okx.entry_checks import unsent
from ..okx.wire import check_symbol, number
from . import MINUTE, NS, PUBLIC, STEP
from .evidence import uid

KEYS = [
    "kind",
    "instId",
    "source",
    "predictionKind",
    "forecastKeySha256",
    "gapReason",
    "featureSha256",
    "inputCloses",
    "inputVolumes",
    "targetStart",
    "assessedAt",
    "generatedAt",
    "decisionId",
    "reviewedAt",
    "reviewId",
    "reviewCode",
    "positionDecision",
    "comparisonSide",
    "side",
    "reason",
    "strategyVersion",
    "strategyId",
    "strategySha256",
    "strategyFloor",
    "strategyLimit",
    "edgeBps",
    "switchCostBps",
    "futureFeeBps",
    "spreadCostBps",
    "impactCostBps",
    "bufferBps",
    "edgeAfterCostBps",
    "spreadBps",
    "submittedAt",
    "createdAt",
    "updatedAt",
    "state",
    "sz",
    "reduceOnly",
    "accFillSz",
    "clOrdId",
    "tradeId",
    "fillTime",
    "fillSz",
    "fillPx",
    "fee",
    "feeCcy",
    "fillPnl",
    "fillNet",
    "slippageBps",
    "referencePx",
    "faultStage",
    "faultKind",
    "faultCode",
    "faultEndpoint",
    "faultRecovered",
    "costSkipped",
    "scanAt",
    "scanStatus",
    "scanPredicted",
    "scanVisited",
    "scanRemaining",
    "scanRefused",
    "scanTotal",
    "scanGaps",
    "scanSymbols",
    "featureTick",
    "featureLot",
    "faceValue",
    "demoTick",
    "demoLot",
]
POSITION = [
    "instId",
    "pos",
    "avgPx",
    "markPx",
    "upl",
    "realizedPnl",
    "fee",
    "fundingFee",
    "currentNet",
    "sessionNet",
    "uTime",
]


def select(row):
    picked = {k: row[k] for k in KEYS if k in row}
    if code := unsent(row):
        picked["entryCheck"] = code
    if row["kind"] == "account":
        picked["positions"] = [{k: p[k] for k in POSITION if k in p} for p in row["positions"]]
    return picked


def numeric(value):
    if value is None:
        return None
    return format(number(str(value), signed=True), "f")


def bp(value):
    if value is None:
        return None
    x = float(numeric(value))
    if not math.isfinite(x):
        raise ValueError
    return x


def token(value):
    return value if isinstance(value, str) and re.fullmatch("[a-zA-Z0-9_.-]{1,48}", value) else None


def side(value):
    return value if value in ("flat", "long", "short") else None


class Bridge:
    def __init__(self, tape):
        self.tape = tape
        self.inputs = OrderedDict()
        self.links = OrderedDict()
        self.positions = {}
        self.extra = OrderedDict()
        self.intents = set()
        self.specs = {}
        self.first_scan = None

    def alias(self, kind, value):
        if not value:
            return None
        key = hashlib.sha256(f"{kind}:{value}".encode()).hexdigest()
        db = self.tape.db
        db.execute("INSERT OR IGNORE INTO local_alias VALUES(?,?)", (key, uid()))
        return db.execute("SELECT alias FROM local_alias WHERE key=?", (key,)).fetchone()[0]

    def capture(self, key, sym, src, rows, recv, ready, p, r):
        self.inputs[key] = (sym, src, rows, recv, ready, p, r)
        if len(self.inputs) > 512:
            self.inputs.popitem(last=False)
            self.tape.health("unpaired_native")

    def signal(self, row, at):
        sym = check_symbol(row["instId"])
        src = PUBLIC if row.get("featureSha256") else "demo"
        if (
            src == PUBLIC
            and row.get("featureTick")
            and row.get("featureLot")
            and row.get("faceValue")
        ):
            fields = (
                numeric(row["featureTick"]),
                numeric(row["featureLot"]),
                numeric(row["faceValue"]),
            )
            if self.specs.get(sym) != fields:
                self.tape.put(
                    "instrument",
                    sym,
                    src,
                    tickSize=fields[0],
                    lotSize=fields[1],
                    ctVal=fields[2],
                    ctValCcy=sym.split("-")[0],
                )
                self.specs[sym] = fields
        end = row.get("targetStart") or row["assessedAt"] // MINUTE * MINUTE
        observed = row.get("scanAt") or row["assessedAt"]
        if self.first_scan is None:
            self.first_scan = observed
        startup = self.first_scan == observed
        t = end
        paired = self.tape.last("sample", sym, src, t) if not startup and t % STEP == 0 else None
        args = self.inputs.pop(row["forecastKeySha256"], None)
        failed = row.get("gapReason")
        bars, pred, generated, cutoff = [], None, None, row["assessedAt"]
        if args is not None and args[3] is not None:
            instrument, feed, raw, recv, ready, p, r = args
            if instrument != sym or feed != src:
                raise ValueError
            bars = self.tape.bars(sym, src, raw, recv, ready, uid(), "native_rest")
            if [x["close"] for x in bars] != row["inputCloses"] or [
                x["volume"] for x in bars
            ] != row["inputVolumes"]:
                raise ValueError
            cutoff = ready[0] // NS
            generated = row["generatedAt"]
            pred = (p, r)
        elif not failed:
            failed = "missing_clock"
        sample, pid = self.tape.sample(
            sym,
            src,
            t,
            cutoff,
            end,
            bars,
            pred,
            generated,
            "startup" if startup else "native",
            failed,
            native=True,
            decision={
                "at": at,
                "spread": bp(row.get("spreadBps")),
                "side": row.get("side"),
                "scheduled": observed,
                "ready": args[4][0] if args else None,
            },
            paired=paired["sampleId"] if paired else None,
        )
        return {
            "sampleId": sample["sampleId"],
            "predictionId": pid,
            "marketSource": src,
            "side": side(row.get("side")),
            "comparisonSide": side(row.get("comparisonSide")),
            "instId": sym,
        }

    def feedback(self, kind, sym, key, *values):
        if kind == "entry_top":
            bid, ask, ts = values
            value = ((bid + ask) / 2, int(ts))
        else:
            value = {"M": "maker", "T": "taker"}[values[0]]
        self.extra[kind, sym, key] = value
        if len(self.extra) > 4096:
            self.extra.popitem(last=False)

    def event(self, row, at):
        kind = row["kind"]
        sym = row.get("instId")
        if kind == "account":
            seen = {}
            for pos in row["positions"]:
                symbol = check_symbol(pos["instId"])
                seen[symbol] = numeric(pos["pos"])
                self.tape.put(
                    "position",
                    symbol,
                    "demo",
                    observedAtMs=at,
                    quantity=seen[symbol],
                    previousQuantity=self.positions.get(symbol),
                    unit="contracts",
                    averagePx=numeric(pos.get("avgPx")),
                    markPx=numeric(pos.get("markPx")),
                    unrealized=numeric(pos.get("upl")),
                    realized=numeric(pos.get("realizedPnl")),
                    fee=numeric(pos.get("fee")),
                    fundingFee=numeric(pos.get("fundingFee")),
                    currentNet=numeric(pos.get("currentNet")),
                    sessionNet=numeric(pos.get("sessionNet")),
                )
            for symbol in self.positions.keys() - seen.keys():
                self.tape.put(
                    "position",
                    symbol,
                    "demo",
                    observedAtMs=at,
                    quantity="0",
                    previousQuantity=self.positions[symbol],
                    unit="contracts",
                    status="confirmed_flat",
                )
            self.positions = seen
            return
        if kind == "error":
            self.tape.health(
                "demo_recovered" if row.get("faultRecovered") else "demo_fault",
                **{
                    k: token(row.get(k))
                    for k in ("faultStage", "faultKind", "faultEndpoint", "faultCode")
                },
            )
            return
        if kind == "session":
            self.tape.health("demo_state", state=token(row.get("state")))
            return
        if row.get("predictionKind") == "three_scan":
            self.tape.put(
                "scan",
                instruments=[check_symbol(s) for s in row.get("scanSymbols", [])],
                src=PUBLIC if row.get("featureSha256") else "demo",
                observedAtMs=at,
                status=token(row.get("scanStatus")),
                **{k: v for k, v in row.items() if k.startswith("scan") and type(v) is int},
            )
            return
        if not sym:
            return
        check_symbol(sym)
        did = self.alias("decision", row.get("reviewId") or row.get("decisionId"))
        signal = row.get("predictionKind") in ("three_minute", "three_minute_gap")
        if signal:
            link = self.signal(row, at)
            if did:
                self.links[did] = link
                if len(self.links) > 4096:
                    removed, _ = self.links.popitem(last=False)
                    self.intents.discard(removed)
        else:
            link = self.links.get(did)
        if kind in ("order", "fill", "protection"):
            mid, mid_at = self.extra.get(("entry_top", sym, row.get("clOrdId")), (None, None))
            liquidity = self.extra.get(("liquidity", sym, row.get("tradeId")))
            slip = None
            if mid and row.get("fillPx") and row.get("side") in ("buy", "sell"):
                sign = 1 if row["side"] == "buy" else -1
                slip = float((D(numeric(row["fillPx"])) - mid) * sign * 10000 / mid)
            self.tape.put(
                "execution",
                sym,
                "demo",
                sampleId=link["sampleId"] if link else None,
                decisionId=did,
                orderId=self.alias("order", row.get("clOrdId")),
                fillId=self.alias(sym, row.get("tradeId")),
                event=kind,
                state=token(row.get("state")),
                recordedAtMs=at,
                createdAtMs=row.get("createdAt"),
                submittedAtMs=row.get("submittedAt"),
                updatedAtMs=row.get("updatedAt"),
                fillTimeMs=row.get("fillTime"),
                side=row.get("side") if row.get("side") in ("buy", "sell") else None,
                reduceOnly=row.get("reduceOnly"),
                quantity=numeric(row.get("sz")),
                filled=numeric(row.get("accFillSz")),
                fillPx=numeric(row.get("fillPx")),
                fillSz=numeric(row.get("fillSz")),
                unit="contracts",
                fee=numeric(row.get("fee")),
                feeCcy="USDT" if row.get("feeCcy") == "USDT" else None,
                realizedGross=numeric(row.get("fillPnl")),
                realizedNet=numeric(row.get("fillNet")),
                slippageBps=bp(row.get("slippageBps")),
                referencePx=numeric(row.get("referencePx")),
                referenceSpec="original_mark",
                liquidity=liquidity,
                decisionMidPx=format(mid, "f") if mid else None,
                decisionMidTsMs=mid_at,
                midSlippageBps=slip,
                missingReasons={
                    **({"liquidity": "not_in_receipt"} if not liquidity else {}),
                    **(
                        {
                            "decisionMidPx": "no_verified_entry_book",
                            "decisionMidTsMs": "no_verified_entry_book",
                        }
                        if not mid
                        else {}
                    ),
                    **({"midSlippageBps": "missing_mid_or_fill"} if slip is None else {}),
                },
                reason=reason(row),
            )
            if kind != "order" or row.get("state") not in ("intent", "rejected"):
                return
            if did and row["state"] == "intent":
                self.intents.add(did)
        if not link or row.get("predictionKind") == "three_minute_label":
            return
        if kind == "risk" and did in self.intents and not row.get("reviewCode"):
            self.intents.discard(did)
            return
        action = "skip"
        if kind == "order":
            action = (
                "reject"
                if row["state"] == "rejected"
                else "close"
                if row.get("reduceOnly")
                else "open"
            )
        elif row.get("reviewCode"):
            action = "hold" if row["reviewCode"] == "renew" else "close"
        elif row.get("positionDecision") == "hold":
            action = "hold"
        elif row.get("costSkipped"):
            action = "reject"
        elif (
            signal and link["side"] in ("long", "short") and row.get("reason") == "本批候选待复核。"
        ):
            action = "candidate"
        self.tape.put(
            "decision",
            link["instId"],
            link["marketSource"],
            sampleId=link["sampleId"],
            predictionId=link["predictionId"],
            decisionId=did or uid(),
            strategyVersion=token(row.get("strategyVersion")) or "builtin-v3",
            strategyId=token(row.get("strategyId")),
            strategySha256=row.get("strategySha256")
            if re.fullmatch("[0-9a-f]{64}", row.get("strategySha256") or "")
            else None,
            decisionAtMs=row.get("reviewedAt") or at,
            side=link["side"],
            comparisonSide=link["comparisonSide"],
            action=action,
            reasonCodes=[
                unsent(row)
                or token(row.get("reviewCode") or row.get("gapReason") or row.get("state"))
                or action
            ],
            reason=reason(row),
            riskGate="blocked"
            if action == "reject"
            else "intent"
            if kind == "order"
            else "not_recorded",
            grossEdgeBps=bp(row.get("edgeBps")),
            estimatedFeeBps=bp(row.get("futureFeeBps")),
            spreadCostBps=bp(row.get("spreadCostBps")),
            observedSpreadBps=bp(row.get("spreadBps")),
            slippageBps=bp(row.get("impactCostBps")),
            fundingCostBps=None,
            totalCostBps=bp(row.get("switchCostBps")),
            bufferBps=bp(row.get("bufferBps")),
            netEdgeBps=bp(row.get("edgeAfterCostBps")),
            thresholdBps=bp(row.get("strategyFloor")),
            comparisonThresholdBps=10,
            costSpec="incremental_switch" if row.get("reviewCode") else "round_trip",
            stage=kind,
        )
