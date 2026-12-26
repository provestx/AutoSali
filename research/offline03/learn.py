"""One isolated daily sample builder and estimator. No other split is available."""

import sys

from core import DAY, PARTS, ROOT, H, read_json, require, save
from market import price_series

if __name__ == "__main__":
    import ProvMO as pm
else:
    from mac_lab import ProvMO as pm


def daily(part, roster, eligible, loader):
    p = PARTS[part]
    attr = {"part": part, "start": p.start, "first": p.first, "stop": p.stop}
    inputs = {**attr, "rows": []}
    labels = {**attr, "rows": []}
    for s in roster:
        bars = loader(s)
        require(
            all(p.start <= t < p.stop and not t % H for t in bars),
            "unexpected price boundary",
        )
        for t in range(p.first, p.stop, DAY):
            require(t + DAY <= p.stop, "overhanging label")
            features = [t - j * H for j in range(26, 1, -1)]
            if s not in eligible:
                row = ["insufficient_train"]
            elif features[0] < p.start:
                row = ["warmup"]
            elif not all(clock in bars for clock in features):
                row = ["feature_gap"]
            else:
                row = ["ok", *(bars[clock].close for clock in features)]
            inputs["rows"].append([s, t, *row])
            if not all(j in bars for j in range(t, t + DAY, H)):
                target = ["label_gap"]
            elif not bars[t].base or not bars[t + 23 * H].base:
                target = ["no_label_volume"]
            else:
                target = ["ok", bars[t].open, bars[t + 23 * H].close]
            labels["rows"].append([s, t, *target])
    return inputs, labels


def rule_check(inputs, labels, criteria):
    """Frozen five-day first-day diagnostic, separate from model scoring."""
    first = inputs["first"]
    planned = sum((r[1] - first) % (5 * DAY) == 0 for r in inputs["rows"])
    outcomes = []
    for a, b in pm._matched(inputs, labels):
        if (a[1] - first) % (5 * DAY):
            continue
        change = a[-1] / a[3] - 1
        direction = (change > 0) - (change < 0)
        filtered = direction if abs(change) > criteria[a[0]] else 0
        truth = (b[-1] > b[-2]) - (b[-1] < b[-2])
        outcomes.append((direction, filtered, truth))

    def summarize(rows, j):
        decided = [r for r in rows if r[j]]
        errors = sum(r[j] != r[2] for r in decided)
        return {
            "classified": len(decided),
            "errors": errors,
            "error_rate": pm._q(errors / len(decided)) if decided else None,
            "abstained": len(rows) - len(decided),
            "coverage": pm._q(len(decided) / len(rows)) if rows else None,
        }

    common = [r for r in outcomes if r[0] and r[1]]
    return {
        "planned": planned,
        "observed": len(outcomes),
        "sign": summarize(outcomes, 0),
        "median": summarize(outcomes, 1),
        "both_sign": summarize(common, 0),
        "both_median": summarize(common, 1),
    }


def build(part):
    data = ROOT / "data"
    out = ROOT / "out"
    out.mkdir()
    criteria = read_json(data / "rules.json")
    require(part in pm.PARTS and len(criteria) == 30, "model split or cohort")
    roster = sorted(criteria)
    expected = {"rules.json"} | {s + ".trade.jsonl.gz" for s in roster}
    if part != "fit24":
        expected.add("model.json")
    require(
        {f.name for f in data.iterdir()} == expected,
        "unexpected data supplied to the estimator",
    )
    x, y = daily(
        part,
        roster,
        {s for s in roster if criteria[s] is not None},
        lambda s: price_series(data, part, s, "trade")[0],
    )
    save(out / "inputs.json", pm._encode(x))
    save(out / "targets.json", pm._encode(y))
    if part == "fit24":
        model = pm._train(x, y)
        save(out / "model.json", pm._encode(model))
    else:
        model = read_json(data / "model.json")
        save(out / "rules.json", pm._encode(rule_check(x, y, criteria)))
    save(out / "metrics.json", pm._encode(pm._score(model, x, y)))


if __name__ == "__main__":
    build(sys.argv[1])
