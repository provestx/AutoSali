"""临时库和内存交易所专用。外部研究声明没有入口。"""

from dataclasses import replace
from decimal import ROUND_CEILING
from decimal import Decimal as D

from autosali import demo_portfolio as portfolio
from autosali.abi.leverage_study import Scenario, advise
from autosali.flow_directional import Directional, journal
from autosali.okx.wire import Endpoint, single
from autosali.strategies.contract import encode, sha
from autosali.updates.payload import require

from .history_input import factor, history
from .offline_sizing import Evidence, Snapshot, ceiling, plan_digest

BAD = "隔离预算证据不一致"


class Candidate(Directional):
    def __init__(self, run, session, minutes, books, *, capsule, consent_pin):
        super().__init__(run)
        db = session._journal
        require(
            run.api.isolated_pair(run) and db.fixture and db.conn.info.dbname.endswith("_test"), BAD
        )
        self.minutes, self.books = minutes, books
        self.pins = {k: history(t, v)[0] for k, (t, v) in minutes.items()}
        self.root = (run.market.materials.digest, run.bounded.pin, db.session_id)
        t = run.market.published.target_ms
        self.capsule = capsule
        self.pin = consent_pin
        m, s, u = capsule
        require((m.parent, s.parent) == self.root[:2] and u.target == t, BAD)
        self.ticket = None
        db.conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS fixture_once ON snapshots
          ((payload->>'fixtureConsumption')) WHERE payload ? 'fixtureConsumption'""")
        self.persist = db.record
        db.record = self.record

    def record(self, at, state, *events):
        records = []
        for item in events:
            if item.get("kind") == "order" and item["state"] == "intent" and not item["reduceOnly"]:
                require(
                    self.ticket
                    and self.ticket["client"] == item["clOrdId"]
                    and self.ticket["symbol"] == item["instId"]
                    and self.ticket["units"] == D(item["sz"])
                    and self.ticket["direction"] == item["side"]
                    and self.ticket["limitPrice"] == D(item["px"]),
                    BAD,
                )
                item = item | {k: str(v) for k, v in self.ticket.items()}
                self.ticket = None
            records.append(item)
        self.persist(at, state, *records)

    def binding(self, session, q):
        run = self.run
        f = run.market.published
        t, rows = self.minutes[q.symbol]
        at, tape = run.market.inventory_tape
        pin, vol, changes = history(t, rows)
        require(
            run.api.isolated_pair(run)
            and session._journal.fixture
            and self.root
            == (run.market.materials.digest, run.bounded.pin, session._journal.session_id)
            and t == at == f.target_ms == self._last
            and pin == self.pins[q.symbol]
            and [D(x[3]) for x in tape[q.symbol]] == [D(v) for _, v in rows],
            BAD,
        )
        return (
            sha(
                encode(
                    [
                        *self.root,
                        pin,
                        t,
                        q.symbol,
                        f.input_sha256,
                        f.auxiliary_sha256,
                        f.journal_pin,
                    ]
                )
            ),
            vol,
            changes,
        )

    def _round(self, session, account, book, f, market, extra, *, review_only=False):
        exits, names = super()._round(
            session, account, book, f, market, extra, review_only=review_only
        )
        if not names or exits or review_only:
            return exits, names
        name = names[0]
        q = market[name]
        self.bound, vol, changes = self.binding(session, q)
        obs = single(self.run.api._reader.get(Endpoint.LEVERAGE, instId=name, mgnMode="isolated"))
        require(
            obs["instId"] == name and obs["mgnMode"] == "isolated" and obs["posSide"] == "net", BAD
        )
        j = journal(book)
        now = self._clock(f.target_ms)
        inv = self._inventory(account, book, j, market, now)

        def exposure(name):
            v = portfolio.exposure(book[name], account.positions[name])
            return replace(v, margin=v.margin.quantize(D("1e-18"), rounding=ROUND_CEILING))

        held = tuple((x.symbol, exposure(x.symbol)) for x in j.positions)
        cap, units = self.entry_limits[name]
        d = self.round.decisions[name]
        p = d.prediction
        side = 1 if d.intent.target_bps > 0 else -1
        peers = []
        for x, (_, risk) in zip(j.positions, held, strict=True):
            series = self.binding(session, market[x.symbol])[2]
            peers.append((series * (1 if x.units > 0 else -1), risk.notional))
        multiplier = factor(changes * side, peers, inv.equity * D(".04"))
        e = Evidence(
            self.pin,
            sha(j.checkpoint()),
            f.target_ms,
            name,
            side,
            400,
            500,
            units,
            abs(p.mean),
            max(D(0), -p.q05 if side > 0 else p.q95),
            vol,
            multiplier,
            D(160),
            D(260),
        )
        a = Snapshot(now, inv, q, int(obs["lever"]), d.cost, cap, held)
        self.args = j, e, a
        self.kw = {"consent_pin": self.pin, "revoked": frozenset(), "plan_pin": plan_digest(e, a)}
        qty = ceiling(*self.capsule, *self.args, **self.kw)
        require(qty > 0, BAD)
        self.entry_limits[name] = min(cap, qty * q.side(side)[2]), qty
        self.books.pop(name, None)
        return exits, [name]

    def recheck(self, row, order, sizing):
        super().recheck(row, order, sizing)
        session, book, _, q, _ = self._armed
        j, e, a = self.args
        require(
            self.bound == self.binding(session, q)[0]
            and journal(book) == j
            and order.leverage == a.existing,
            BAD,
        )
        raw = self.books[q.symbol]
        bid, bsize, *_ = raw["bids"][0]
        ask, asize, *_ = raw["asks"][0]
        z = replace(
            q,
            at_ms=int(raw["ts"]),
            bid=D(bid),
            ask=D(ask),
            bid_units=D(bsize),
            ask_units=D(asize),
            mark=order.signal.terms.mark,
        )
        require(
            z.at_ms == int(sizing["entryQuoteAt"])
            and self.run.api._reader._research_top == (z.bid, z.ask, raw["ts"])
            and D(sizing["entryVwap"]) == (z.ask if e.side > 0 else z.bid),
            BAD,
        )
        b = replace(a, now=self._clock(e.target), quote=z, cost_bps=D(sizing["estimatedCostBps"]))
        qty = ceiling(*self.capsule, *self.args, **self.kw, reprice=b)
        value = order.quantity * q.face * max(order.price, z.mark)
        require(order.quantity <= qty and value <= self.entry_limits[q.symbol][0], BAD)
        require(
            order.reservation.normal * 10000 <= value * e.normal_bps
            and order.reservation.backup * 10000 <= value * e.backup_bps,
            BAD,
        )
        bp = value * 10000 / a.account.equity
        advice = advise(
            self.run.bounded,
            Scenario(
                e.target,
                e.side,
                a.existing,
                3,
                bp,
                D(400),
                bp,
                D(80),
                e.volatility_bps,
                b.cost_bps,
                e.edge_bps * e.side,
                D(4),
                {i: D(10000) / i - 300 for i in (1, 2, 3)},
            ),
        )
        self.ticket = {
            "fixtureConsumption": sha(encode([session._journal.session_id, e.target, q.symbol])),
            "binding": self.bound,
            "plan": self.kw["plan_pin"],
            "reprice": plan_digest(e, b),
            "client": order.client_id,
            "symbol": q.symbol,
            "units": order.quantity,
            "direction": "buy" if e.side > 0 else "sell",
            "limitPrice": order.price,
            "notional": value,
            "actual": a.existing,
            "suggested": advice.suggested,
        }
