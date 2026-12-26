"""Deterministic independent five-day paper paths. No network or account code."""

import csv
import gzip
import io
import math
import statistics
from contextlib import contextmanager
from typing import NamedTuple

from audit import prices, read_funding, verify_ranking
from common import DAY, INPUTS, ROOT, H, bounds, require, utc

CAPITAL = 10000
NOTIONAL = 500
PARTICIPATION = 0.0001
WINDOW = 5 * DAY
METHODS = ("sign", "median")


class Cost(NamedTuple):
    fee_bp: int
    slip_bp: int
    debit_only: bool = False
    lag: int = 2


COSTS = {
    "base": Cost(5, 3),
    "fee2": Cost(10, 3),
    "slip2": Cost(5, 6),
    "both2": Cost(10, 6),
    "both3": Cost(15, 9),
    "fund_debit": Cost(5, 3, True),
    "delay": Cost(5, 3, False, 3),
}


def signal(bars, t, lag):
    cutoff = t - lag * H
    if any(cutoff - i * H not in bars for i in range(25)):
        return None
    return bars[cutoff].close / bars[cutoff - 24 * H].close - 1


def fit(bars, start, stop):
    require(all(start <= t < stop for t in bars), "training boundary")
    n = (stop - start) // H - 26
    values = [
        abs(x)
        for t in range(start + 26 * H, stop, H)
        if (x := signal(bars, t, 2)) is not None
    ]
    good = n > 0 and len(values) >= 0.95 * n
    return {
        "expected": n,
        "usable": len(values),
        "median": statistics.median(values) if good else None,
    }


def train(root=INPUTS):
    start, stop = bounds("train")
    return {
        "from": utc(start),
        "until": utc(stop),
        "models": {
            s: fit(prices(root, s, "trade", "train")[0], start, stop)
            for s in verify_ranking(root)
        },
    }


class Event(NamedTuple):
    t: int
    feature: float
    direction: int
    action: str
    requested: float
    delta: float
    position: float
    open: float
    mark_close: float
    funding: float
    rate: float
    mark_open: float
    capacity: float


def decide(bar, pos, direction, last):
    limit = bar.base * PARTICIPATION
    if last or not direction or direction * pos < 0:
        qty = -pos
        action = "close" if qty else "flat"
    elif pos:
        qty, action = 0.0, "hold"
    elif not bar.contracts:
        return "reject_no_volume", 0.0, 0.0, limit
    else:
        unit = bar.base / bar.contracts
        lots = math.floor(NOTIONAL / (unit * bar.close))
        if not lots:
            return "reject_lot", 0.0, 0.0, limit
        qty, action = direction * unit * lots, "open"
    if abs(qty) > limit:
        return "reject_exit" if pos else "reject_entry", qty, 0.0, limit
    return action, qty, qty, limit


def path(trades, marks, rates, start, stop, threshold, lag):
    """All causal decisions precede current-bar mark-to-market. Never prefilter by future fills."""
    events = []
    pos = 0.0
    for t in range(start, stop, H):
        x = signal(trades, t, lag)
        if x is None:
            return events, "feature_gap", t
        if t not in trades or t not in marks:
            return events, "trade_gap" if t not in trades else "mark_gap", t
        if t in rates:
            rate = rates[t]
        else:
            rate = None if t % (8 * H) == 0 else 0.0
        if rate is None:
            return events, "unverified_funding", t
        charge = pos * marks[t].open * rate
        direction = (x > threshold) - (x < -threshold)
        action, request, delta, capacity = decide(
            trades[t - lag * H], pos, direction, t == stop - H
        )
        pos += delta
        events.append(
            Event(
                t,
                x,
                direction,
                action,
                request,
                delta,
                pos,
                trades[t].open,
                marks[t].close,
                charge,
                rate,
                marks[t].open,
                capacity,
            )
        )
        if delta and not trades[t].base:
            return events, "unconfirmed_fill", t
    if pos:
        return events, "unclosed", stop - H
    return events, "ok", None


def book(events, cost, ledger=None):
    """Cost changes do not alter size. Reuse identical events for each price stress."""
    cash = peak = CAPITAL
    fees = impact = funding = turnover = gross = worst = 0.0
    for e in events:
        fill = (
            e.open * (1 + math.copysign(cost.slip_bp / 10000, e.delta))
            if e.delta
            else 0.0
        )
        fee = abs(e.delta) * fill * cost.fee_bp / 10000
        slip = e.delta * (fill - e.open)
        charge = abs(e.funding) if cost.debit_only else e.funding
        gross -= e.delta * e.open
        fees += fee
        impact += slip
        funding += charge
        turnover += abs(e.delta) * fill
        cash -= charge + fee + e.delta * fill
        equity = cash + e.position * e.mark_close
        peak = max(peak, equity)
        worst = min(worst, equity / peak - 1)
        if ledger is not None:
            ledger(e, fill, fee, slip, equity)
    require(
        math.isclose(gross - fees - impact - funding, cash - CAPITAL, abs_tol=1e-7),
        "cash identity",
    )
    return tuple(
        round(x, 10)
        for x in (
            gross,
            fees,
            impact,
            funding,
            turnover,
            100 * (cash / CAPITAL - 1),
            100 * worst,
        )
    )


@contextmanager
def output(path, header):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".partial")
    with tmp.open("wb") as raw:
        target = (
            gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=5)
            if path.suffix == ".gz"
            else raw
        )
        with io.TextIOWrapper(target, encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(header.split())
            yield writer.writerow
    tmp.replace(path)


HEAD = "symbol window start method scenario status failed_at hours fills rejects exit_rejects held_hours gross fees slip funding turnover net_pct dd_pct"
LOG = "symbol window method lag " + " ".join(Event._fields) + " fill fee slip equity"


def evaluate(part, frozen, dest, root=INPUTS, audit=ROOT / "audit"):
    require(part in ("validation", "holdout"), part)
    raw_start, stop = bounds(part)
    first = raw_start + 2 * DAY
    symbols = verify_ranking(root)
    require(
        set(frozen["models"]) == set(symbols)
        and frozen["until"] == utc(bounds("train")[1]),
        "model does not match frozen cohort",
    )
    all_rates = read_funding(audit / part / "funding.csv.gz", part, symbols)
    with (
        output(dest / part / "windows.csv", HEAD) as result,
        output(dest / part / "ledger.csv.gz", LOG) as log,
    ):
        for sym in symbols:
            tau = frozen["models"][sym]["median"]
            trades = prices(root, sym, "trade", part)[0]
            marks = prices(root, sym, "mark", part)[0]
            for w, start in enumerate(range(first, stop, WINDOW)):
                require(start + WINDOW <= stop, "window spills over")
                for method in METHODS:
                    for lag in (2, 3):
                        if tau is None:
                            events, status, at = [], "insufficient_train", None
                        else:
                            threshold = tau if method == "median" else 0.0
                            events, status, at = path(
                                trades,
                                marks,
                                all_rates[sym],
                                start,
                                start + WINDOW,
                                threshold,
                                lag,
                            )
                        detail = (
                            len(events),
                            sum(e.delta != 0 for e in events),
                            sum(e.action.startswith("reject") for e in events),
                            sum(e.action == "reject_exit" for e in events),
                            sum(e.position != 0 for e in events),
                        )

                        def record(
                            event, fill, fee, impact, equity, key=(sym, w, method, lag)
                        ):
                            log((*key, *event, fill, fee, impact, equity))

                        for name, cost in COSTS.items():
                            if cost.lag != lag:
                                continue
                            callback = record if name in ("base", "delay") else None
                            metrics = book(events, cost, callback)
                            result(
                                (
                                    sym,
                                    w,
                                    utc(start),
                                    method,
                                    name,
                                    status,
                                    utc(at) if at else "",
                                    *detail,
                                    *(metrics if status == "ok" else [""] * 7),
                                )
                            )
