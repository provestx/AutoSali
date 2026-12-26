"""Learning, label timing, scoring and denominator tests."""

import copy
import unittest

from core import DAY, PARTS, ROOT, H, read_json
from learn import daily, rule_check
from mac_lab import ProvMO as pm
from market import Bar
from measures import classification, composition, gap, grouped
from test_replay import SYM


def toy(first, days):
    return {
        t: Bar(100, 200, 100, 100 + (t // H) % 100, 1, 1, 100)
        for t in range(first - 48 * H, first + days * DAY, H)
    }


class Learning(unittest.TestCase):
    def test_t_minus_2_and_future_only_labels(self):
        p = PARTS["validation24"]
        bars = toy(p.first, 60)
        first = p.first
        xa, ya = daily("validation24", [SYM], {SYM}, lambda _: bars)
        self.assertEqual(
            xa["rows"][0][3:], [bars[first - j * H].close for j in range(26, 1, -1)]
        )
        self.assertEqual(
            ya["rows"][0][3:], [bars[first].open, bars[first + 23 * H].close]
        )
        bars[first] = bars[first]._replace(open=140.0)
        bars[first - H] = bars[first - H]._replace(close=200.0)
        xb, yb = daily("validation24", [SYM], {SYM}, lambda _: bars)
        self.assertEqual(xa["rows"][0], xb["rows"][0])
        self.assertNotEqual(ya["rows"][0], yb["rows"][0])
        del bars[first + 5 * H]
        xc, yc = daily("validation24", [SYM], {SYM}, lambda _: bars)
        self.assertEqual(xa["rows"][0], xc["rows"][0])
        self.assertEqual(yc["rows"][0][2], "label_gap")

    def test_no_time_crossing(self):
        p = PARTS["fit24"]
        bars = toy(p.first + 2 * DAY, 178)
        x, y = daily("fit24", [SYM], {SYM}, lambda _: bars)
        self.assertEqual([r[2] for r in x["rows"][:3]], ["warmup", "warmup", "ok"])
        self.assertEqual(y["rows"][-1][1] + DAY, p.stop)
        bars[p.stop] = bars[p.stop - H]
        with self.assertRaises(ValueError):
            daily("fit24", [SYM], {SYM}, lambda _: bars)

    def test_features(self):
        self.assertEqual(pm._features([100] * 25), (0.0, 0.0, 0.0, 0.0, 0.0, 0.0))
        self.assertEqual(pm._features(list(range(1, 26)))[-2:], (1.0, 0.5))
        for vals in ([1] * 26, [0] * 25, [float("nan")] * 25, [True] * 25):
            with self.assertRaises(ValueError):
                pm._features(vals)
        self.assertEqual(pm._design([99, -99], [0, 0], [1, 1]), (1, 6, -6))

    def test_no_fit_on_heldout(self):
        with self.assertRaises(ValueError):
            pm._train({"part": "holdout24"}, {"part": "holdout24"})

    def test_auc_reference(self):
        self.assertEqual(pm._auc([(0.1, 0), (0.2, 1)]), 1)
        self.assertEqual(pm._auc([(0.2, 0), (0.2, 1)]), 0.5)
        self.assertEqual(pm._auc([(0.1, 1), (0.3, 0)]), 0)
        self.assertIsNone(pm._auc([(0.5, 1)]))
        r = pm._scores([(0.75, 1), (0.75, 0)])
        self.assertEqual((r["error_count"], r["brier"]), (1, 0.3125))

    def test_training_not_rule_alias(self):
        model = read_json(ROOT / "models/ProvMO-0.1.json")
        self.assertEqual(
            (model["name"], model["version"], model["fit"]["rows"]),
            ("ProvMO", "0.1", 4984),
        )
        self.assertEqual(len(model["weights"]), 6)
        self.assertGreater(sum(abs(x) for x in model["weights"]), 0.0)
        self.assertLess(
            model["fit"]["final_log_loss"], model["fit"]["initial_log_loss"]
        )
        self.assertIsNone(pm._predict_row(model, [SYM, 0, "warmup"]))

    def test_labels_do_not_change_prediction(self):
        model = read_json(ROOT / "models/ProvMO-0.1.json")
        p = PARTS["validation24"]
        x, y = daily("validation24", [SYM], {SYM}, lambda s: toy(p.first, 60))
        a = pm._score(model, x, y)
        ya = copy.deepcopy(y)
        for row in ya["rows"]:
            row[3:] = [150, 125]
        b = pm._score(model, x, ya)
        self.assertEqual(
            a["candidate"]["mean_probability"], b["candidate"]["mean_probability"]
        )
        self.assertNotEqual(a["candidate"]["brier"], b["candidate"]["brier"])
        ya["rows"][0][1] += H
        with self.assertRaises(ValueError):
            pm._score(model, x, ya)

    def test_rule_diagnostic_is_selective(self):
        p = PARTS["holdout24"]
        x, y = daily("holdout24", [SYM], {SYM}, lambda _: toy(p.first, 100))
        stats = rule_check(x, y, {SYM: 1.0})
        self.assertEqual(
            (stats["planned"], stats["observed"], stats["median"]["classified"]),
            (20, 20, 0),
        )
        self.assertIsNone(stats["both_median"]["error_rate"])


class Matched(unittest.TestCase):
    def test_all_denominators(self):
        paths = []
        for status in ("insufficient_train", "mark_gap", "unclosed", "ok"):
            paths.append(
                {
                    "status": status,
                    "fills": "0",
                    "volume_rejects": "0",
                    "lot_rejects": "0",
                    "entry_rejects": "1",
                }
            )
        a, b, c, d = paths
        self.assertEqual(classification(a, a), ("training", "insufficient_train"))
        self.assertEqual(classification(b, c), ("missing", "mark_gap"))
        self.assertEqual(classification(c, c), ("blocked", "both"))
        self.assertEqual(classification(d, c), ("blocked", "median"))
        self.assertEqual(classification(d, d), ("idle", "capacity"))
        e = {**d, "fills": "2"}
        self.assertEqual(classification(e, d), ("active", "sign"))
        self.assertEqual(classification(e, e), ("active", "both"))
        self.assertIsNone(gap({"net_bp": ""}, {"net_bp": "0"}, "net_bp"))

    def test_duplicate_or_unmatched_paths(self):
        p = {"symbol": SYM, "window": "1", "mode": "reset", "method": "median"}
        for data in ([p], [p, p]):
            with self.assertRaises(ValueError):
                list(grouped(data))

    def test_uncounted_category_fails(self):
        with self.assertRaises(ValueError):
            composition([{"category": "active", "reason": "other"}])
