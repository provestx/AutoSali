"""Worker executed with only one split of prices and the data needed for that split."""

import csv
import gzip
import io
import sys

from accounting import carry_waits, metrics
from core import (
    PARTS,
    ROOT,
    SIDES,
    SPAN,
    emit,
    json_file,
    names,
    read_json,
    require,
    utc,
)
from market import price_series, read_rates
from simulation import Event, fit, play


def fit_model(folder, part, roster):
    p = PARTS[part]
    require(not p.warm, "fit on evaluation data")
    return {
        "from": utc(p.start),
        "until": utc(p.stop),
        "models": {
            s: fit(price_series(folder, part, s, "trade")[0], p.start, p.stop)
            for s in roster
        },
    }


def check_model(model, part, roster):
    p = PARTS[part]
    fit_span = PARTS[p.training]
    require(
        p.warm >= 26
        and fit_span.stop <= p.start
        and p.first + len(p.windows) * SPAN == p.stop,
        "purge and window boundaries",
    )
    require(
        model["from"] == utc(fit_span.start)
        and model["until"] == utc(fit_span.stop)
        and set(model["models"]) == set(roster),
        "wrong model origin",
    )
    for spec in model["models"].values():
        require(
            0 <= spec["usable"] <= spec["expected"] == fit_span.hours - 26
            and (spec["median"] is not None)
            == (spec["usable"] * 100 >= spec["expected"] * 95),
            "training eligibility",
        )


def evaluate(folder, part, roster, model, dest):
    check_model(model, part, roster)
    p = PARTS[part]
    rates = read_rates(folder / "rates.csv.gz", part, roster)
    paths, waits = [], []
    counts = {"reset": 0, "carry": 0}
    biggest = 0.0
    with (
        (dest / "hours.csv.gz").open("wb") as f,
        gzip.GzipFile(
            fileobj=f, filename="", mode="wb", compresslevel=4, mtime=0
        ) as stream,
        io.TextIOWrapper(stream, encoding="utf-8", newline="") as t,
    ):
        writer = csv.writer(t, lineterminator="\n")
        writer.writerow(("symbol", "window", "method", "mode", *Event._fields))
        for sym in roster:
            trades = price_series(folder, part, sym, "trade")[0]
            marks = price_series(folder, part, sym, "mark")[0]
            threshold = model["models"][sym]["median"]
            ranges = [
                (w, "reset", begin, begin + SPAN) for w, begin in enumerate(p.windows)
            ]
            if not p.frozen:
                ranges.append((-1, "carry", p.first, p.stop))
            for w, mode, start, stop in ranges:
                for side in SIDES:
                    band = (
                        0.0 if side == "sign" and threshold is not None else threshold
                    )
                    path = play(trades, marks, rates[sym], start, stop, band)
                    info, error = metrics(
                        sym, w, side, mode, start, stop, path, old=bool(p.frozen)
                    )
                    biggest = max(biggest, error)
                    paths.append(info)
                    counts[mode] += len(path.events)
                    writer.writerows(
                        (sym, (e.t - p.first) // SPAN, side, mode, *e)
                        for e in path.events
                    )
                    if mode == "carry":
                        waits.extend((sym, side, *x) for x in carry_waits(path.events))
    emit(dest / "paths.csv", list(paths[0]), (p.values() for p in paths))
    emit(
        dest / "waits.csv",
        "symbol method boundary_t position capacity mark hours_observed resolved closed_at funding_while_waiting cost_to_close nonzero_signals",
        waits,
    )
    json_file(
        dest / "reconciliation.json",
        {
            "max_abs_error_usdt": biggest,
            "hours": counts,
            "paths": len(paths),
            "exit_episodes": len(waits),
        },
    )


def run(part):
    import os

    # The parent provides a fresh directory. Data filenames and stage are whitelisted.
    folder = ROOT / "data"
    out = ROOT / "out"
    out.mkdir()
    roster = names(folder / "ranking.csv")
    p = PARTS[part]
    expected = {"ranking.csv"} | {s + ".trade.jsonl.gz" for s in roster}
    if p.warm:
        expected |= {s + ".mark.jsonl.gz" for s in roster} | {
            "rates.csv.gz",
            "model.json",
        }
    require(set(os.listdir(folder)) == expected, "unexpected cross-split data files")
    if not p.warm:
        json_file(out / "model.json", fit_model(folder, part, roster))
    else:
        evaluate(folder, part, roster, read_json(folder / "model.json"), out)


if __name__ == "__main__":
    run(sys.argv[1])
