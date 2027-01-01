"""仅内存模拟传输的探索执行演练。调用原订单适配器，不接收用户凭据或网络地址。"""

import json
import sqlite3
from dataclasses import replace
from decimal import Decimal as D
from uuid import uuid4

import httpx

from . import demo_portfolio as portfolio
from .abi.contracts import Portfolio
from .abi.explore import ERROR, bind
from .abi.forecast_group import REVIEW
from .abi.pair_review import Leg
from .demo_fifteen import STRICT, options
from .demo_session_orders import QUOTE_MS, Account, intent, reconcile, reduce_only, restore
from .demo_session_receipts import accepted, receipt
from .demo_three_strategy import FULL, exit_signal
from .explore_preview import Tape, preview
from .explore_recovery import quotes, read_evidence
from .flow_directional import costs, inputs, journal
from .flow_orders import _row
from .okx.demo import DemoError
from .okx.wire import Endpoint as E
from .risk.portfolio import DEMO_EXIT_COST
from .updates.payload import require


class FixtureRun:
    mode = STRICT
    settings = options(STRICT, FULL)

    def __init__(self, api, authorization, path, *, wait):
        self.api = api
        require(api._fixture_run(self) and not api._running, ERROR)
        self.wait = wait
        self.auth = authorization
        self.w = bind(**authorization)
        self.pin = self.w.pin
        self.seats = self.w.seats
        self.rule = self.w.module.rule
        self.arm = None
        self.db = sqlite3.connect(path)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS session(pin TEXT PRIMARY KEY, id TEXT, last INTEGER, book TEXT);
        CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY, target INTEGER, symbol TEXT,
        pending TEXT, events TEXT, reducing INTEGER, UNIQUE(target,symbol,reducing));
        CREATE TABLE IF NOT EXISTS reviews(target INTEGER PRIMARY KEY, evidence TEXT);
        """)
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO session SELECT ?,?,0,'{}' WHERE NOT EXISTS (SELECT 1 FROM session)",
                (self.pin, uuid4().hex),
            )
        self.session, self.last, self.book = self.state()
        self.clock = api.account_clock

    def state(self):
        row = self.db.execute(
            "SELECT id,last,book FROM session WHERE pin=?", (self.pin,)
        ).fetchone()
        require(row, ERROR)
        return row[0], row[1], json.loads(row[2])

    def start(self):
        require(self.api._fixture_run(self), ERROR)
        return self.api.start(public_input=True, target_percent=FULL, fifteen=self)

    def close(self):
        self.api.pause()
        self.db.close()

    def account(self):
        require(self.api._fixture_run(self), ERROR)
        return Account.read(self.api, self.clock, "fixture")

    def _audit(self, action):
        account = self.account()
        require(not self.pending() and not self.api._unknown, ERROR)
        risk = portfolio.validate(account, self.book, self.clock(), limit=self.seats)
        positions = {}
        for name, pos in account.positions.items():
            leg = self.book[name]
            require(pos.margin and pos.margin > 0, ERROR)
            positions[name] = {
                "leverage": leg["leverage"],
                "net": str(pos.net),
                "averagePrice": str(pos.average),
                "confirmedQuantity": str(abs(pos.net)),
                "protectedQuantity": str(abs(pos.net)),
                "side": 1 if pos.net > 0 else -1,
                **{
                    k: leg[k]
                    for k in (
                        "lastTarget",
                        "oppositeStreak",
                        "firstQuantity",
                        "lastAdjustment",
                        "addedQuantity",
                        "addCount",
                        "signal",
                    )
                },
                "margin": str(pos.margin),
                "notional": str(abs(pos.net) * D(leg["face"]) * pos.mark),
            }
        margin = sum((D(x["margin"]) for x in positions.values()), D(0))
        gross = sum((D(x["notional"]) for x in positions.values()), D(0))
        fills = [
            e
            for (events,) in self.db.execute(
                "SELECT events FROM requests WHERE target=?", (self.last,)
            )
            for e in json.loads(events)
            if e["kind"] == "fill"
        ]
        costs = [
            json.loads(v[0])["plan"]
            for v in self.db.execute(
                "SELECT pending FROM requests WHERE target=? AND reducing=0", (self.last,)
            )
        ]
        summary = {
            "source": "fixture",
            "expectedCostBps": {x["symbol"]: x["estimatedCostBps"] for x in costs},
            "actualFills": [
                {k: e[k] for k in ("clOrdId", "fee", "slippageBps", "fillPx", "fillSz", "instId")}
                for e in fills
            ],
            "exitReserve": str(risk.notional * DEMO_EXIT_COST),
            "action": action,
            "at": self.last,
            "positions": positions,
            "equity": str(account.balance.equity),
            "available": str(account.balance.available),
            "margin": str(margin),
            "gross": str(gross),
            "ratio": str(margin / account.balance.equity),
            "riskNormal": str(risk.normal),
            "riskBackup": str(risk.backup),
            "fees": str(-sum((D(e["fee"]) for e in fills), D(0))),
            "realizedGross": str(sum((D(e["fillPnl"]) for e in fills), D(0)))
            if all(e["fillPnl"] is not None for e in fills)
            else None,
        }
        with self.db:
            self.db.execute("INSERT INTO reviews VALUES(?,?)", (self.last, json.dumps(summary)))
        return action

    def protect(self, *, closing=False):
        """独立于预测、目录和新开仓权限。已有未决仅锁定对应合约的重复写入。"""
        account = self.account()
        busy = {x["intent"]["body"]["instId"] for x in self.pending()}
        attempted = False
        for name, leg in list(self.book.items()):
            if name in busy:
                continue
            h = leg["holding"]
            sub = portfolio.scoped(account, name)
            pos = sub.positions.get(name)
            if not pos or pos.net != D(h["net"]) or sub.orders:
                continue
            if (
                closing
                or self.clock() >= h["exitAt"] + 60000
                or not sub.covered(h, self.clock())
                or exit_signal(self, pos.net, pos.average, pos.mark)
                or (pos.mark - D(h["normal"])) * pos.net <= 0
            ):
                attempted = True
                self._send(reduce_only(h, sub, self.clock()), pos.mark, uuid4().hex)
        return attempted

    def _grant(self, target):
        w = bind(
            **(
                self.auth
                | {"target": target, "confirmation": self.auth["confirmation"] | {"target": target}}
            )
        )
        require(w.pin == self.pin and target >= self.auth["target"], ERROR)
        return w

    def preflight(self, row, at, occupied):
        require(
            self.arm
            and self.api._fixture_run(self)
            and row == self.arm[0]
            and 0 <= at - self.arm[1]["observedAt"] < QUOTE_MS
            and self.w.target <= at < self.w.target + 60000
            and self.w == self._grant(self.w.target)
            and occupied == self.book
            and self.book == self.state()[2]
            and not self.pending(),
            ERROR,
        )
        return row["side"]

    def recheck(self, row, order, sizing):
        expected, plan, _ = self.arm
        require(
            row == expected
            and order.side == plan["side"]
            and order.symbol == plan["symbol"]
            and order.quantity == D(plan["quantity"])
            and order.price == D(plan["limit"])
            and order.leverage == plan["leverage"]
            and order.reservation.notional == D(plan["plannedNotional"])
            and all(
                sizing[k] == plan["sizing"][k]
                for k in (
                    "entryFeeBps",
                    "entrySpreadBps",
                    "entrySlipBps",
                    "entryDriftBps",
                    "entryVwap",
                )
            )
            and order.ioc
            and not order.reduce_only,
            ERROR,
        )
        self.arm = (expected, plan, True)

    def consume(self, row, at, occupied):
        side = self.preflight(row, at, occupied)
        require(self.arm[2], ERROR)
        self.arm = None
        return side

    def pending(self):
        return [
            json.loads(r[0])
            for r in self.db.execute("SELECT pending FROM requests WHERE events IS NULL")
        ]

    def _save(self, book):
        self.db.execute("UPDATE session SET book=? WHERE pin=?", (json.dumps(book), self.pin))

    def _resolve(self, item):
        p = item["intent"]
        order = restore(p)

        def check():
            try:
                detail = self.api.order(
                    order.symbol, order.client_id, exchange_id=order.exchange_id or None
                )
                fills = self.api.fills(order.symbol, detail["ordId"])
                account = self.account()
            except DemoError as exc:
                if exc.kind in ("not_found", "timeout", "network"):
                    raise ConnectionError from exc
                raise
            now = self.clock()
            result = receipt(order, detail, fills, now, D(p["accFillSz"]))
            if not result.terminal:
                raise TimeoutError
            prior = self.book.get(order.symbol, {}).get("holding")
            sub = portfolio.scoped(account, order.symbol)
            _, held, events = reconcile(p, result, sub, prior, "fixture")
            for event in events:
                event["source"] = "fixture"
            book = self.book.copy()
            emergency = False
            if held:
                pos = sub.positions[order.symbol]
                emergency = not (sub.covered(held, now) and pos.margin and pos.margin > 0)
                if order.reduce_only:
                    require(not emergency, "只减仓后余仓保护未核清")
                if not order.reduce_only:
                    require(
                        pos.average
                        == sum(x.price * x.quantity for x in result.trades) / result.cumulative,
                        ERROR,
                    )
                    held["average"] = str(pos.average)
                    book[order.symbol] = {
                        "holding": held,
                        "face": item["face"],
                        "reserve": p["reserve"],
                        "leverage": item["leverage"],
                        "lastTarget": self.last,
                        "oppositeStreak": 0,
                        "firstQuantity": str(result.cumulative),
                        "lastAdjustment": result.at_ms,
                        "addedQuantity": "0",
                        "addCount": 0,
                        "signal": "open",
                    }
                else:
                    book[order.symbol] = {**book[order.symbol], "holding": held}
            else:
                book.pop(order.symbol, None)
            if not order.reduce_only and not emergency:
                portfolio._inventory(account, book, now, limit=self.seats, reconciling=True)
            elif not held:
                require(not sub.stops and not sub.orders, ERROR)
            with self.db:
                require(
                    self.db.execute(
                        "UPDATE requests SET events=? WHERE id=? AND events IS NULL",
                        (json.dumps(events), order.client_id),
                    ).rowcount
                    == 1
                )
                self._save(book)
            self.book = book
            self.api._terminal_verified(order.client_id, result.order_id)
            if emergency:
                self._send(reduce_only(held, sub, now), pos.mark, uuid4().hex)
                raise ValueError("首仓保护或保证金未核清，已请求只减仓")
            return True

        return read_evidence(
            check,
            clock=self.clock,
            wait=self.wait,
            deadline=self.clock() + 1000,
            urgent=lambda: False,
        )

    def recover(self):
        require(self.api._fixture_run(self), ERROR)
        self.session, self.last, self.book = self.state()
        resolved = [self._resolve(item) for item in self.pending()]
        return all(resolved)

    def _send(self, order, ref, decision, deadline=None, plan=None):
        require(self.api._fixture_run(self), ERROR)
        if not order.reduce_only:
            require(
                not self.pending()
                and self._grant(self.last) == self.w
                and plan
                and plan["pin"] == self.pin
                and plan["target"] == self.last,
                ERROR,
            )
        p = intent(order, decision, ref, self.session)
        if not order.reduce_only:
            p.update(exitAt=self.last + REVIEW.step, entryUntil=self.last + 60000)
        item = {
            "intent": p,
            "plan": plan,
            "leverage": order.leverage,
            "face": None if order.reduce_only else str(order.signal.instrument.contract_value),
        }
        with self.db:
            self.db.execute(
                "INSERT INTO requests VALUES(?,?,?,?,NULL,?)",
                (
                    order.client_id,
                    self.last,
                    order.symbol,
                    json.dumps(item),
                    int(order.reduce_only),
                ),
            )
        try:
            ack = self.api.place(p["body"], deadline=deadline)
            p["ordId"] = accepted(ack, order.client_id)
            p["state"] = "accepted"
            with self.db:
                self.db.execute(
                    "UPDATE requests SET pending=? WHERE id=?", (json.dumps(item), order.client_id)
                )
        except DemoError as exc:
            if not exc.unknown:
                if self.api.submitted_at(order.client_id) is None:
                    with self.db:
                        self.db.execute(
                            "UPDATE requests SET events='[]' WHERE id=?", (order.client_id,)
                        )
                raise
        return self._resolve(item)

    def _snapshot(self, name, q):
        get = self.api._reader.get
        family = name.removesuffix("-SWAP")
        query = {"instType": "SWAP", "instId": name}
        try:
            rows = {e: get(e, **query) for e in (E.PUBLIC, E.PRODUCTS, E.MARK)}
            rows[E.LEVERAGE] = get(E.LEVERAGE, instId=name, mgnMode="isolated")
            rows[E.TIERS] = get(
                E.TIERS, instType="SWAP", instFamily=family, tdMode="isolated", tier="1"
            )
            rows[E.FEES] = get(E.FEES, instType="SWAP", instFamily=family)
            rows[E.BOOK] = get(E.BOOK, instId=name, sz="100")
        except httpx.TransportError as exc:
            raise ConnectionError from exc
        except DemoError as exc:
            if exc.kind in (
                "authentication",
                "permission",
                "environment",
                "ip",
                "clock",
                "redirect",
                "account",
            ):
                self.api.pause()
                raise RuntimeError("模拟身份或账户异常") from exc
            if exc.kind in ("network", "timeout"):
                raise ConnectionError from exc
            raise
        return Tape(self.clock(), name, rows), q

    def review(self, f, committed, fees):
        require(self.api._fixture_run(self) and self.api._fifteen is self, ERROR)
        self.api.verify()
        if not self.recover():
            self.protect()
            return "pending"
        target = f.target_ms
        require(
            self.clock() >= target and self.clock() < target + 60000 and target > self.last, ERROR
        )
        if self.protect():
            with self.db:
                self.db.execute("UPDATE session SET last=?", (target,))
            self.last = target
            return "protect"
        try:
            w = self._grant(target)
        except ValueError:
            self.protect(closing=True)
            raise
        account = self.account()
        material = self.auth["material"]
        cap, signals = inputs(material, w.module, f, journal(self.book), self.clock(), committed)
        require(cap.scope == "offline", ERROR)
        issues = {}

        def read_market():
            try:
                return self.api.pair_quotes(
                    set(signals) | set(self.book), set(self.book), target + 60000, issues
                )
            except DemoError as exc:
                if exc.kind in ("timeout", "network"):
                    raise ConnectionError from exc
                raise

        current = read_evidence(
            read_market,
            clock=self.clock,
            wait=self.wait,
            deadline=min(target + 60000, account.read_at_ms + QUOTE_MS),
            urgent=lambda: self.api._exits_only,
        )
        if current is None:
            if self.protect(closing=True):
                with self.db:
                    self.db.execute("UPDATE session SET last=?", (target,))
                self.last = target
            return "unavailable"
        market = {q.symbol: q for q in current}
        self.w = w
        self.rule = w.module.rule
        exits = []
        extended = {}
        alternatives = []
        if w.review and self.book:
            for name in market.keys() - self.book.keys():
                try:
                    p, row = signals[name]
                    q = market[name]
                    _, total, _ = costs(
                        p, row, q, fees[name], self.clock(), q.minimum * q.face * q.mark
                    )
                    signal = replace(self.rule, coverCosts=False).decide(
                        p, Portfolio((), self.seats, total), cap
                    )
                    if signal.action == "enter" and abs(p.mean) - total >= -w.loss_bps:
                        alternatives.append(abs(p.mean) - total)
                except (ValueError, ArithmeticError, KeyError, TypeError):
                    continue
        alternative = max(alternatives, default=None)
        for name, leg in self.book.items():
            held = leg["holding"]
            pos = account.positions[name]
            try:
                p, row = signals[name]
                q = market[name]
                ongoing, total, _ = costs(
                    p, row, q, fees[name], self.clock(), abs(pos.net) * q.face * q.mark
                )
                require(
                    target == held["exitAt"]
                    and not exit_signal(self, pos.net, pos.average, pos.mark)
                    and (pos.mark - D(held["normal"])) * pos.net > 0
                    and pos.net == D(held["net"])
                    and portfolio.scoped(account, name).covered(held, self.clock()),
                    ERROR,
                )
                rule = replace(self.rule, coverCosts=False)
                if w.review:
                    require(
                        leg["lastTarget"] + REVIEW.step == target
                        and (-p.q05 if pos.net > 0 else p.q95) <= rule.tailBps,
                        ERROR,
                    )
                    fresh = rule.decide(p, Portfolio((), w.seats, total), cap)
                    net = abs(p.mean) - total
                    keep, streak, reason = w.review.decide(
                        aligned=p.mean * (1 if pos.net > 0 else -1),
                        streak=leg["oppositeStreak"],
                        strong=fresh.action == "enter" and net >= -w.loss_bps,
                        reverse_net=net,
                        alternative_net=alternative,
                        exit_cost=(total - ongoing) / 2,
                    )
                    require(keep, ERROR)
                else:
                    vote = rule.decide(
                        p, Portfolio(((name, 1 if pos.net > 0 else -1),), w.seats, ongoing), cap
                    )
                    require(vote.action == "hold" and abs(p.mean) - ongoing >= -w.loss_bps, ERROR)
                    streak, reason = 0, "hold"
                extended[name] = {
                    **leg,
                    "holding": {**held, "exitAt": target + REVIEW.step},
                    "lastTarget": target,
                    "oppositeStreak": streak,
                    "signal": reason,
                }
            except (KeyError, ValueError, ArithmeticError, TypeError):
                exits.append(name)
        updated = self.book | extended
        with self.db:
            require(
                self.db.execute(
                    "UPDATE session SET last=? WHERE last=? AND pin=?",
                    (target, self.last, self.pin),
                ).rowcount
                == 1,
                ERROR,
            )
            self._save(updated)
        self.last = target
        self.book = updated
        if exits:
            for name in exits:
                h = self.book[name]["holding"]
                order = reduce_only(h, portfolio.scoped(self.account(), name), self.clock())
                if not self._send(order, account.positions[name].mark, uuid4().hex):
                    return "pending"
            return self._audit("exit")
        portfolio.validate(account, self.book, self.clock(), limit=self.seats, strategy=self)
        if len(self.book) == self.seats:
            return self._audit("hold")

        def read(name):
            return self._snapshot(name, market[name])

        snaps, _ = quotes(
            set(market) - self.book.keys(),
            read,
            read,
            clock=self.clock,
            wait=self.wait,
            deadline=min(target + 60000, account.read_at_ms + QUOTE_MS),
            urgent=lambda: self.api._exits_only,
        )
        plans, skips = preview(
            w,
            material,
            f,
            committed,
            account,
            self.book,
            now=self.clock(),
            products=self.api._scan_products,
            snapshots=snaps,
            fees=fees,
        )
        self.gaps = skips | issues.get("issues", {})
        opened = False
        for plan in plans:
            if len(self.book) >= self.seats:
                break
            name = plan["symbol"]
            q = market[name]
            account = self.account()
            used = portfolio.validate(
                account, self.book, self.clock(), limit=self.seats, strategy=self
            )
            if (
                used.notional + D(plan["plannedNotional"])
            ) * 10000 > account.balance.equity * w.gross_bps:
                continue
            row = _row(Leg(name, name, D(plan["side"])), q, target)
            self.rule = replace(w.module.rule, targetBps=plan["ceilingBps"])
            plan["observedAt"] = q.at_ms
            self.arm = (row.copy(), plan, False)
            try:
                order, stamp = self.api.short_horizon_order(account, row, self.book)
            except (ValueError, ArithmeticError):
                if not self.api._running:
                    raise
                self.api.discard_entry()
                self.gaps[name] = "重新定价未通过"
                continue
            finally:
                self.arm = None
            if not self._send(
                order, q.mark, row["decisionId"], min(stamp + QUOTE_MS, target + 60000), plan
            ):
                return "pending"
            opened |= name in self.book
        return self._audit("open" if opened else "hold" if self.book else "flat")
