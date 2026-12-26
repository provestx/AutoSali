"""Second, decimal implementation. Independently trace archived samples to raw OKX pages.

This verifier has no training or model-selection entry point. It reconstructs the dates,
coverage gates, feature vector, label and probability from the original text prices.
"""

import argparse
import gzip
import json
from collections import Counter
from decimal import Decimal as D
from decimal import localcontext
from itertools import groupby, pairwise

from core import (
    DAY,
    INPUTS,
    PARTS,
    REF,
    ROOT,
    H,
    filehash,
    names,
    read_json,
    require,
    sha,
    utc,
)
from mac_lab import ProvMO as reader
from release_lab import REG


def series(part, symbol):
    p = PARTS[part]
    directory = REF / "inputs/train" if part == "fit02" else INPUTS / part
    source = directory / f"{symbol}.trade.jsonl.gz"
    data, pages = {}, {}
    with gzip.open(source, "rt", encoding="utf-8") as stream:
        for line in stream:
            record = json.loads(line)
            body = record.pop("body")
            key = record["sha256"]
            require(
                sha(body.encode()) == key and len(body.encode()) == record["bytes"],
                "page digest",
            )
            pages[key] = record
            answer = json.loads(body)
            require(answer["code"] in ("0", "51001"), "unrecognized response")
            for value in answer["data"]:
                t = int(value[0])
                if p.start <= t < p.stop:
                    require(
                        t not in data and t % H == 0 and value[-1] == "1",
                        "bar time or confirmation",
                    )
                    data[t] = (value[1], value[4], value[6], key)
    return data, pages


def eligibility(part):
    t = PARTS[part].training
    p = PARTS[t]
    cohort = (REF / "inputs" if t == "fit02" else INPUTS) / "cohort/ranking.csv"
    roster = names(cohort)
    trained = read_json(ROOT / f"models/{t}.json")["models"]
    output = {}
    for sym in sorted(roster):
        data, _ = series(t, sym)
        # Count adjacent 25-bar runs, ending before the very last bar in this split.
        consecutive = ok = 0
        for clock in range(p.first, p.stop - 2 * H, H):
            consecutive = consecutive + 1 if clock in data else 0
            ok += consecutive >= 25
        expected = (p.stop - p.first) // H - 26
        output[sym] = ok * 20 >= expected * 19
        require(
            ok == trained[sym]["usable"]
            and expected == trained[sym]["expected"]
            and output[sym] == (trained[sym]["median"] is not None),
            ("independent coverage", sym),
        )
    return output


def sample(data, t, eligible, start):
    x = list(range(t - 26 * H, t - H, H))
    y = list(range(t, t + DAY, H))
    if not eligible:
        feature = ["insufficient_train"]
    elif x[0] < start:
        feature = ["warmup"]
    elif not data.keys() >= set(x):
        feature = ["feature_gap"]
    else:
        feature = ["ok", *(float(data[clock][1]) for clock in x)]
    if not data.keys() >= set(y):
        target = ["label_gap"]
    elif min(D(data[y[0]][2]), D(data[y[-1]][2])) == 0:
        target = ["no_label_volume"]
    else:
        target = ["ok", float(data[y[0]][0]), float(data[y[-1]][1])]
    return x, y, feature, target


def probability(prices, model):
    """Use differences of decimal logarithms, not the reader's binary ratios."""
    logs = [x.ln() for x in prices]
    returns = [b - a for a, b in pairwise(logs)]
    width = max(prices) - min(prices)
    features = [
        returns[-1],
        sum(returns[-6:]),
        sum(returns),
        (sum(r * r for r in returns) / 24).sqrt(),
        D(sum(x > 0 for x in returns)) / 24,
        (prices[-1] - min(prices)) / width - D("0.5") if width else D(0),
    ]
    z = model["intercept"]
    rows = []
    for i, raw in enumerate(features):
        standardized = (raw - model["center"][i]) / model["scale"][i]
        clipped = min(D(6), max(D(-6), standardized))
        contribution = clipped * model["weights"][i]
        z += contribution
        rows.append(
            {
                "code": model["features"][i],
                "raw": str(raw),
                "standardized_clipped": str(clipped),
                "weight": str(model["weights"][i]),
                "logit_contribution": str(contribution),
            }
        )
    odds = z.exp()
    return odds / (1 + odds), rows


def independent_auc(items):
    # Rank-sum identity with midranks for ties, independently from the reader's pair counting.
    positive = sum(y for p, y in items)
    n = 0
    rank_sum = D(0)
    for _, group in groupby(sorted(items), lambda r: r[0]):
        truth = [y for p, y in group]
        rank_sum += D(2 * n + len(truth) + 1) / 2 * sum(truth)
        n += len(truth)
    if not positive or n == positive:
        return None
    return (rank_sum - D(positive * (positive + 1)) / 2) / (positive * (n - positive))


def audit_phase(part, eligible, one=None):
    model = json.loads((REG / "model.json").read_bytes(), parse_float=D)
    reference = read_json(REG / "model.json")
    x, y = (read_json(REG / f"{part}.{name}.json") for name in ("inputs", "targets"))
    p = PARTS[part]
    grid = range(p.first, p.stop, DAY)
    require(len(x["rows"]) == len(y["rows"]) == len(grid) * len(eligible), "panel size")
    index, ties = 0, 0
    scored = []
    errors, statuses, max_error = 0, Counter(), D(0)
    for symbol, allowed in eligible.items():
        if one and not one.startswith(symbol + "@"):
            index += len(grid)
            continue
        data, pages = series(part, symbol)
        for t in grid:
            idx = index
            index += 1
            if one and one != symbol + "@" + utc(t)[:10]:
                continue
            a, b = x["rows"][idx], y["rows"][idx]
            history, horizon, feature, target = sample(data, t, allowed, p.start)
            require(
                a == [symbol, t, *feature] and b == [symbol, t, *target],
                ("sample mismatched", symbol, utc(t)),
            )
            require(
                history[-1] + H == t - H
                and horizon[-1] + H <= p.stop
                and len(history) == 25
                and len(horizon) == 24,
                "calendar drift",
            )
            status = feature[0] if feature[0] != "ok" else target[0]
            statuses[status] += 1
            prob = reader._predict_row(reference, a)
            if status != "ok":
                require(
                    feature[0] == "ok" or prob is None, "prediction without a feature"
                )
                if one:
                    return {
                        "part": part,
                        "sample_id": one,
                        "feature": feature[0],
                        "label": target[0],
                        "probability_up_24h": prob,
                        "scored": False,
                    }
                continue
            prices = [D(data[clock][1]) for clock in history]
            pred, explanation = probability(prices, model)
            released = D(str(prob))
            error = abs(pred - released)
            require(
                error < D("1e-11") and (pred >= D("0.5")) == (released >= D("0.5")),
                ("independent prediction", symbol, utc(t)),
            )
            max_error = max(error, max_error)
            opening, closing = D(data[t][0]), D(data[t + 23 * H][1])
            up = int(closing > opening)
            ties += int(closing == opening)
            errors += int((pred >= D("0.5")) != up)
            scored.append((pred, up))
            if one:
                return {
                    "software": "AutoSali",
                    "name": "ProvMO",
                    "version": reference["version"],
                    "scope": "offline_history_only",
                    "part": part,
                    "sample_id": one,
                    "scored": True,
                    "feature_input_closes": [
                        [utc(clock), data[clock][1], data[clock][3]]
                        for clock in history
                    ],
                    "bar_time": "opening UTC, confirmed one hour later",
                    "feature_cutoff": utc(t - H),
                    "label_from": utc(t),
                    "label_until": utc(t + DAY),
                    "open": str(opening),
                    "close": str(closing),
                    "strictly_up": up,
                    "label_open_page": data[t][3],
                    "label_close_page": data[t + 23 * H][3],
                    "probability_up_24h": prob,
                    "decimal_check": str(pred),
                    "squared_error": str((released - up) ** 2),
                    "intercept": str(model["intercept"]),
                    "feature_contributions": explanation,
                    "model_sha256": filehash(REG / "model.json"),
                    "pages": {
                        k: pages[k]
                        for k in sorted({data[i][3] for i in history + horizon})
                    },
                }
    require(not one, "unknown archived sample")
    stats = read_json(REG / f"{part}.metrics.json")
    n = len(scored)
    base = model["fit"]["base_rate"]
    brier = sum((r - y) ** 2 for r, y in scored) / n
    reference_brier = sum((base - y) ** 2 for r, y in scored) / n
    loss = -sum((r if y else 1 - r).ln() for r, y in scored) / n
    auc = independent_auc(scored)
    require(
        index == stats["planned"]
        and n == stats["eligible"]
        and errors == stats["candidate"]["error_count"]
        and sum(y for _, y in scored) == stats["positive"]
        and ties == stats["ties"]
        and {k: v for k, v in statuses.items() if k != "ok"} == stats["excluded"],
        "count disagreement",
    )
    for actual, expected in (
        (brier, stats["candidate"]["brier"]),
        (loss, stats["candidate"]["log_loss"]),
        (reference_brier, stats["training_rate"]["brier"]),
        (auc, stats["candidate"]["auc"]),
    ):
        require(
            abs(actual - D(str(expected))) < D("1e-11"),
            ("independent metric", part, str(actual), expected),
        )
    return {
        "positions": index,
        "usable": n,
        "statuses": dict(statuses),
        "errors": errors,
        "ties": ties,
        "max_probability_difference": format(max_error, ".3E"),
        "brier": format(brier, ".12f"),
        "constant_brier": format(reference_brier, ".12f"),
        "log_loss": format(loss, ".12f"),
        "auc": format(auc, ".12f"),
    }


def audit(part=None, one=None):
    with localcontext() as ctx:
        ctx.prec = 36
        if one:
            return audit_phase(part, eligibility(part), one)
        gates = {k: eligibility(k) for k in ("fit24", "fit02")}
        reports = {p: audit_phase(p, gates[PARTS[p].training]) for p in reader.PARTS}
        return {
            "model": "ProvMO",
            "version": "0.1",
            "checked": "raw prices to labels and probabilities",
            "decimal_precision": ctx.prec,
            "parts": reports,
            "positions": sum(v["positions"] for v in reports.values()),
            "usable": sum(v["usable"] for v in reports.values()),
        }


if __name__ == "__main__":
    from integrity import check_all, verify_inputs

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", nargs=2, metavar=("PART", "SYMBOL@YYYY-MM-DD"))
    args = parser.parse_args()
    check_all()
    verify_inputs()
    if args.sample:
        if args.sample[0] not in reader.PARTS:
            parser.error("invalid phase")
        result = audit(*args.sample)
    else:
        result = audit()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
