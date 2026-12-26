"""One causal state machine for independent windows and the separate carry diagnostic."""

import math
from dataclasses import dataclass
from statistics import median
from typing import NamedTuple

from core import SPAN, H, require

CAPITAL = 10000.0
TARGET = 500.0
PARTICIPATION = 0.0001
FEE_BP = 5
SLIP_BP = 3


def feature(trades, t):
    end = t - 2 * H
    if all(end - offset * H in trades for offset in range(25)):
        return trades[end].close / trades[end - 24 * H].close - 1
    return None


def fit(trades, start, stop):
    require(all(start <= t < stop and not t % H for t in trades), "training boundary")
    theory = (stop - start) // H - 26
    require(theory > 0, "training calendar")
    xs = [
        abs(x)
        for t in range(start + 26 * H, stop, H)
        if (x := feature(trades, t)) is not None
    ]
    return {
        "expected": theory,
        "usable": len(xs),
        "median": median(xs) if len(xs) * 100 >= 95 * theory else None,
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
    fill: float
    fee: float
    slip: float
    equity: float
    previous: float
    unit: float
    signal_close: float
    drawdown_bp: float
    boundary: int
    retry_since: int | None


@dataclass
class State:
    cash: float = CAPITAL
    position: float = 0.0
    peak: float = CAPITAL
    pending: int | None = None


def intent(bar, position, direction, force):
    """No execution price, future volume, mark, fee or terminal information is supplied."""
    capacity = bar.base * PARTICIPATION
    unit = bar.base / bar.contracts if bar.contracts else 0.0
    if position and (force or direction * position <= 0):
        request = -position
        reason = "close"
    elif position:
        return "hold", 0.0, 0.0, capacity, unit
    elif not direction or force:
        return "flat", 0.0, 0.0, capacity, unit
    elif not unit:
        return "reject_no_volume", 0.0, 0.0, capacity, unit
    else:
        lots = math.floor(TARGET / (unit * bar.close))
        if lots < 1:
            return "reject_lot", 0.0, 0.0, capacity, unit
        request = direction * unit * lots
        reason = "open"
    if abs(request) > capacity:
        return (
            ("reject_exit" if position else "reject_entry"),
            request,
            0.0,
            capacity,
            unit,
        )
    return reason, request, request, capacity, unit


def step(state, t, x, threshold, boundary, signal, trade, mark, rate):
    direction = int(x > threshold) - int(x < -threshold)
    before = state.position
    since = state.pending
    action, requested, change, limit, unit = intent(
        signal, before, direction, boundary or since is not None
    )
    require(
        since is None or before and action in ("reject_exit", "close"),
        "priority for carried exit",
    )
    payment = before * mark.open * rate
    fill = trade.open * (1 + math.copysign(SLIP_BP / 10000, change)) if change else 0.0
    fee = abs(change) * fill * FEE_BP / 10000
    slip = change * (fill - trade.open)
    state.cash -= payment + fee + change * fill
    state.position += change
    if not state.position:
        state.pending = None
    elif boundary and since is None:
        state.pending = t
    equity = state.cash + state.position * mark.close
    state.peak = max(equity, state.peak)
    dd = 10000 * (equity / state.peak - 1)
    return Event(
        t,
        x,
        direction,
        action,
        requested,
        change,
        state.position,
        trade.open,
        mark.close,
        payment,
        rate,
        mark.open,
        limit,
        fill,
        fee,
        slip,
        equity,
        before,
        unit,
        signal.close,
        dd,
        int(boundary),
        since,
    )


class PathResult(NamedTuple):
    events: list[Event]
    status: str
    failed_at: int | None


def play(trades, marks, rates, first, stop, threshold):
    """One window for the main estimate, or a complete phase for carry. No daily reset."""
    require(
        stop > first and (stop - first) % SPAN == 0 and not first % H,
        "five-day boundary",
    )
    if threshold is None:
        return PathResult([], "insufficient_train", None)
    require(math.isfinite(threshold) and threshold >= 0, "threshold")
    state = State()
    events = []
    for t in range(first, stop, H):
        x = feature(trades, t)
        if x is None:
            return PathResult(events, "feature_gap", t)
        if t not in trades or t not in marks:
            return PathResult(events, "trade_gap" if t not in trades else "mark_gap", t)
        rate = rates.get(t, None if t % (8 * H) == 0 else 0.0)
        if rate is None:
            return PathResult(events, "unverified_funding", t)
        end = (t - first + H) % SPAN == 0
        e = step(
            state, t, x, threshold, end, trades[t - 2 * H], trades[t], marks[t], rate
        )
        events.append(e)
        if e.delta and not trades[t].base:
            return PathResult(events, "unconfirmed_fill", t)
    return (
        PathResult(events, "unclosed", stop - H)
        if state.position
        else PathResult(events, "ok", None)
    )
