"""Independent, synthetic checks for historical book timing and reported groupings."""

import json
import unittest
from decimal import Decimal

from common import ROOT
from diagnostics import common_latency
from micro import snapshot, static_price
from summary import load


class BookTiming(unittest.TestCase):
    @staticmethod
    def message(ms, action, asks, bids):
        return (
            json.dumps(
                {
                    "instId": "S",
                    "ts": str(ms),
                    "action": action,
                    "asks": asks,
                    "bids": bids,
                }
            )
            + "\n"
        ).encode()

    def test_last_message_at_or_before_cutoff(self):
        raw = (
            self.message(900, "snapshot", [[11, 4], [12, 3]], [[10, 5]])
            + self.message(1001, "update", [[11, 0], [12, 9]], [])
            + self.message(1100, "update", [], [[10, 3]])
            + self.message(1101, "snapshot", [[20, 2]], [[18, 2]])
        )
        slices = snapshot(raw, "S", 1000)
        self.assertEqual(slices[0], ("ok", 100, [(11, 4), (12, 3)], [(10, 5)]))
        self.assertEqual(slices[100], ("ok", 0, [(12, 9)], [(10, 3)]))
        self.assertEqual(slices[1000], ("ok", 899, [(20, 2)], [(18, 2)]))

    def test_no_future_snapshot_fallback(self):
        slices = snapshot(
            self.message(1001, "snapshot", [[11, 1]], [[10, 1]]), "S", 1000
        )
        self.assertEqual(slices[0][0], "no_snapshot")
        self.assertEqual(slices[100][0], "ok")

    def test_stale_book_is_not_priced(self):
        self.assertEqual(
            snapshot(self.message(1, "snapshot", [[11, 1]], [[10, 1]]), "S", 1002)[0][
                0
            ],
            "stale",
        )

    def test_crossed_book(self):
        self.assertEqual(
            snapshot(self.message(1, "snapshot", [[10, 1]], [[11, 1]]), "S", 1)[0][0],
            "invalid_book",
        )

    def test_time_order(self):
        with self.assertRaises(ValueError):
            snapshot(
                self.message(10, "snapshot", [[11, 1]], [[10, 1]])
                + self.message(9, "update", [], []),
                "S",
                10,
            )

    def test_multiple_levels_without_inventing_remaining_depth(self):
        levels = [(Decimal(1), Decimal(2)), (Decimal(2), Decimal(3))]
        self.assertEqual(static_price(levels, Decimal(4)), (Decimal("1.5"), 2))
        self.assertEqual(static_price(levels, Decimal(6)), (None, None))


class SavedWindows(unittest.TestCase):
    def test_common_clock_intersection(self):
        for part in ("validation", "holdout"):
            d = load(ROOT / "results" / part / "windows.csv")
            keys = [
                k
                for k in d["base", "sign"]
                if all(
                    d[c, m][k]["status"] == "ok"
                    for c in ("base", "delay")
                    for m in ("sign", "median")
                )
            ]
            self.assertEqual(common_latency(part, d)[1], len(keys))
            self.assertTrue(all(len(c) == 720 for c in d.values()))

    def test_never_report_pnl_for_unclosed(self):
        d = load(ROOT / "results/holdout/windows.csv")
        self.assertTrue(
            any(r["status"] == "unclosed" for r in d["base", "sign"].values())
        )
        for cells in d.values():
            for r in cells.values():
                if r["status"] != "ok":
                    self.assertEqual(r["net_pct"], "")


class ReportChecks(unittest.TestCase):
    @staticmethod
    def read(name):
        import csv

        with (ROOT / name).open() as f:
            return list(csv.DictReader(f))

    def test_all_denominators_accounted_for(self):
        rows = self.read("diagnostics/comparison_set.csv")
        for d in self.read("diagnostics/censoring.csv"):
            part = d["part"]
            counts = {r["status"]: int(r["windows"]) for r in rows if r["part"] == part}
            self.assertEqual(sum(counts.values()), 720)
            self.assertEqual(
                counts["paired_active"] + counts["paired_flat"], int(d["comparable"])
            )
            self.assertEqual(
                counts["no_train"] + int(d["comparable"]) + int(d["unresolved"]), 720
            )
            diff = self.read(f"results/{part}/paired.csv")[0]
            weighted = float(diff["diff_pp"]) * 100 * int(d["comparable"])
            self.assertAlmostEqual(
                float(d["hypothetical_offset_bp"]) * int(d["unresolved"]) + weighted,
                0.0,
                places=5,
            )

    def test_sample_by_clock_and_not_method_count(self):
        requests = self.read("micro/sample.csv")
        times = {
            (r["part"], r["symbol"], r["t"]) for r in requests if r["case"] == "sample"
        }
        self.assertEqual(len(times), len({(p, s) for p, s, _ in times}))
        flags = {
            (r["part"], r["symbol"], r["t"]) for r in requests if r["case"] == "flag"
        }
        self.assertFalse(times & flags)
        self.assertEqual(len(flags), 2)
        for part in ("validation", "holdout"):
            observed = {
                r["symbol"]
                for r in self.read(f"results/{part}/liquidity.csv")
                if r["lag"] == "2" and int(r["fills"])
            }
            self.assertEqual({s for p, s, _ in times if p == part}, observed)

    def test_missing_depth_never_contributes(self):
        rows = self.read("micro/output/cases.csv")
        self.assertEqual(len(rows), 3 * len(self.read("micro/sample.csv")))
        for r in rows:
            if r["status"] == "ok":
                self.assertLessEqual(int(r["age_ms"]), 1000)
                self.assertGreaterEqual(int(r["age_ms"]), 0)
                if Decimal(r["quantity"]) > 0:
                    self.assertGreaterEqual(Decimal(r["vwap"]), Decimal(r["ask"]))
                else:
                    self.assertLessEqual(Decimal(r["vwap"]), Decimal(r["bid"]))
            else:
                self.assertEqual(
                    (r["vwap"], r["vs_open_bp"], r["vs_mid_bp"]), ("", "", "")
                )

    def test_report_references(self):
        import re

        for name in ("README.md", "REPRODUCE.md", "DATA_NOTES.md"):
            for link in re.findall(r"\]\(([^)]+)\)", (ROOT / name).read_text()):
                if not link.startswith("https://"):
                    self.assertTrue((ROOT / link).is_file(), link)
