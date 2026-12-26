"""Check cash against changes in marked inventory. Keep failed exits explicit."""

import math
from collections import Counter

from core import SPAN, H, require, utc
from simulation import CAPITAL, FEE_BP, SLIP_BP


def close(x, y, tag):
    require(math.isclose(x, y, abs_tol=1e-7, rel_tol=1e-11), (tag, x, y))


def reconcile(events, start, stop):
    prior = price = 0.0
    nav = peak = CAPITAL
    worst = max_diff = 0.0
    for j, e in enumerate(events):
        require(
            start + j * H == e.t < stop
            and e.previous == prior
            and e.boundary == int((j + 1) * H % SPAN == 0),
            "event continuity",
        )
        delta = e.position - prior
        require(
            delta == e.delta and (not delta or abs(delta) <= e.capacity),
            "infeasible fill",
        )
        require(
            (e.action.startswith("reject") and not delta) or e.requested == delta,
            "request mismatch",
        )
        if e.action in ("reject_exit", "reject_entry"):
            require(abs(e.requested) > e.capacity, "refusal without binding limit")
        if e.retry_since is not None:
            require(
                e.retry_since < e.t
                and e.action in ("close", "reject_exit")
                and prior != 0,
                "exit priority",
            )
        impact = abs(delta) * e.open * SLIP_BP / 10000
        turnover = abs(delta * e.open + impact)
        fee = turnover * FEE_BP / 10000
        funding = e.rate * prior * e.mark_open
        close(e.slip, impact, "slippage")
        close(e.fee, fee, "transaction fee")
        close(abs(delta) * e.fill, turnover, "fill amount")
        close(e.funding, funding, "funding on old position")
        nav = math.fsum(
            (
                nav,
                prior * (e.open - price),
                e.position * (e.mark_close - e.open),
                -fee,
                -impact,
                -funding,
            )
        )
        peak = max(peak, nav)
        dd = (nav - peak) / peak * 10000
        worst = min(worst, dd)
        close(dd, e.drawdown_bp, "marked drawdown")
        close(nav, e.equity, "marked reconciliation")
        max_diff = max(max_diff, abs(nav - e.equity))
        prior, price = e.position, e.mark_close
    return worst, max_diff


def carry_waits(events):
    for i, e in enumerate(events):
        if e.boundary and e.position and e.retry_since is None:
            tail = []
            for x in events[i + 1 :]:
                if x.retry_since != e.t:
                    break
                tail.append(x)
            cleared = bool(tail and tail[-1].action == "close")
            rejected = tail[:-1] if cleared else tail
            require(
                e.action == "reject_exit"
                and all(x.action == "reject_exit" for x in rejected),
                "pending sequence",
            )
            if not cleared:
                require(
                    i + len(tail) + 1 == len(events),
                    "pending exit silently disappeared",
                )
            yield (
                e.t,
                e.position,
                e.capacity,
                e.mark_close,
                len(tail),
                int(cleared),
                tail[-1].t if cleared else None,
                round(math.fsum(x.funding for x in tail), 10),
                round(math.fsum(x.fee + x.slip for x in tail), 10),
                sum(bool(x.direction) for x in tail),
            )


def amount(v):
    return round(v, 10) if v is not None else None


def metrics(symbol, window, method, mode, start, stop, path, old=False):
    events, status, failed = path
    complete = status in ("ok", "unclosed")
    settled = status == "ok"
    require(
        (not complete or len(events) == (stop - start) // H)
        and (not settled or events[-1].position == 0)
        and (
            status != "unclosed"
            or events[-1].position
            and events[-1].action == "reject_exit"
        ),
        "terminal state",
    )
    dd, error = reconcile(events, start, stop)
    acts = Counter(e.action for e in events)
    fills = acts["open"] + acts["close"]
    last = events[-1] if events else None
    expenses = math.fsum(e.fee for e in events)
    slip = math.fsum(e.slip for e in events)
    fund = math.fsum(e.funding for e in events)
    turnover = math.fsum(abs(e.delta) * e.fill for e in events)
    gross = math.fsum(-e.delta * e.open for e in events)
    residual = last.position * last.mark_close if last else 0.0
    if last:
        close(
            gross + residual - expenses - slip - fund,
            last.equity - CAPITAL,
            "window P&L",
        )
    tail = 0
    for e in reversed(events):
        if e.action != "reject_exit":
            break
        tail += 1
    attempted = [e for e in events if e.action in ("open", "reject_entry")]
    best = max((e.capacity / abs(e.requested) for e in attempted), default=None)
    min_lot = min(
        (e.signal_close * e.unit for e in events if e.action == "reject_lot"),
        default=None,
    )
    score = (last.equity - CAPITAL) * 10000 / CAPITAL if last else None
    show_mark = complete and not old
    return {
        "symbol": symbol,
        "window": window,
        "method": method,
        "mode": mode,
        "start": utc(start),
        "stop": utc(stop),
        "status": status,
        "failed_at": utc(failed) if failed is not None else None,
        "hours": len(events),
        "fills": fills,
        "opens": acts["open"],
        "closes": acts["close"],
        "held_hours": sum(bool(e.position) for e in events),
        "rejects": sum(n for k, n in acts.items() if k.startswith("reject_")),
        "lot_rejects": acts["reject_lot"],
        "volume_rejects": acts["reject_no_volume"],
        "entry_rejects": acts["reject_entry"],
        "exit_rejects": acts["reject_exit"],
        "flat_hours": acts["flat"],
        "hold_hours": acts["hold"],
        "gross": amount(gross) if settled else None,
        "fees": amount(expenses) if last else None,
        "slip": amount(slip) if last else None,
        "funding": amount(fund) if last else None,
        "turnover": amount(turnover) if last else None,
        "net_bp": amount(score) if settled else None,
        "dd_bp": amount(dd) if settled else None,
        "marked_bp": amount(score) if show_mark else None,
        "marked_dd_bp": amount(dd) if show_mark else None,
        "residual_usdt": amount(residual) if complete else None,
        "position": last.position if last else None,
        "last_request": last.requested if last else None,
        "last_capacity": last.capacity if last else None,
        "consecutive_exit_rejects": tail if last else None,
        "best_entry_capacity_fraction": amount(best),
        "min_rejected_lot_usdt": amount(min_lot),
        "blocked_boundaries": sum(e.boundary and bool(e.position) for e in events),
        "crossings": sum(
            e.boundary and bool(e.position) and e.t + H < stop for e in events
        ),
        "retry_hours": sum(e.retry_since is not None for e in events),
        "funding_on_retry": amount(
            math.fsum(e.funding for e in events if e.retry_since is not None)
        )
        if last
        else None,
    }, error
