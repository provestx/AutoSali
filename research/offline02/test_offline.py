"""Unit and negative control tests. Fabricated paths here are never empirical inputs."""

import gzip
import io
import json
import tempfile
import unittest
import zipfile
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import audit
import collect
import crosscheck
import engine
import reconcile
import run
import summary
from audit import Bar
from common import DAY, INPUTS, RANK_DAYS, ROOT, START, H, bounds, cohort, sha


def synthetic():
    trades = {
        i * H: Bar(100, 101, 99, 100, 100000.0, 100000.0, 10000000.0)
        for i in range(-60, 121)
    }
    marks = {t: Bar(100, 101, 99, 100) for t in trades}
    rates = {i * H: 0.001 for i in range(0, 121, 8)}
    return trades, marks, rates


def compressed(name, content):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as z:
        z.writestr(name[:-4] + ".csv", content)
    return output.getvalue()


class Quality(unittest.TestCase):
    def test_rank_ties_seven_days_no_replacement(self):
        days = {
            d: {f"S{i:02}": (1440, 0, Decimal(10)) for i in range(31)}
            for d in RANK_DAYS
        }
        days[RANK_DAYS[0]]["S00"] = (1439, 0, Decimal("1e6"))
        actual = collect.rank(days)
        self.assertEqual(actual[0][1], "S01")
        self.assertEqual(actual[-1][1:], ("S00", 10, 1, 0))

    def test_rank_uses_median(self):
        days = {
            d: {f"S{i:02}": (1440, 0, Decimal(i + 1)) for i in range(31)}
            for d in RANK_DAYS
        }
        days[RANK_DAYS[2]]["S00"] = (1440, 0, Decimal("1e10"))
        self.assertEqual(collect.rank(days)[-1][1], "S00")

    def test_archive_boundaries(self):
        self.assertEqual(bounds("train")[1], bounds("validation")[0])
        self.assertEqual(bounds("validation")[1], bounds("holdout")[0])
        for p in ("validation", "holdout"):
            start, stop = bounds(p)
            self.assertEqual(stop - (start + 2 * DAY), 24 * engine.WINDOW)
            self.assertGreaterEqual(start + 2 * DAY - 27 * H, start)

    def test_status_and_value_flags(self):
        valid = ["0", "100", "101", "99", "100", "345", "345", "34500", "1"]
        for i, val in [
            (1, "-1"),
            (2, "nan"),
            (3, "101"),
            (7, "inf"),
            (6, "0"),
            (7, "1"),
            (8, "0"),
        ]:
            invalid = valid[:]
            invalid[i] = val
            with self.assertRaises(ValueError):
                audit.candle(invalid, "trade")

    def test_duplicate_timestamp_even_if_hash_recomputed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            s = cohort()[0]
            name = Path("train") / (s + ".trade.jsonl.gz")
            (root / "train").mkdir()
            with gzip.open(INPUTS / name, "rt") as f:
                meta = json.loads(next(f))
            data = json.loads(meta["body"])
            data["data"][1] = data["data"][0]
            raw = json.dumps(data).encode()
            meta.update(body=raw.decode(), sha256=sha(raw), bytes=len(raw))
            with gzip.open(root / name, "wt") as f:
                f.write(json.dumps(meta) + "\n")
            with self.assertRaisesRegex(ValueError, "duplicate"):
                audit.prices(root, s, "trade", "train")

    def test_raw_hash_required(self):
        with self.assertRaises(ValueError):
            audit.verified(
                b"fruit", {"bytes": 5, "url": "source", "sha256": sha(b"other")}
            )

    def test_anchors_extra_and_invalid(self):
        d = {0: "0.00", H: ".01", 2 * H: ".02", 4 * H: "invalid", 16 * H: ".002"}
        m = {0: "0", H: ".02", 4 * H: "invalid", 12 * H: ".001", 16 * H: ".002"}
        statuses = {t // H: s for t, _, _, s in audit.funding_rows(d, m, 0, DAY)}
        self.assertEqual(
            statuses,
            {
                0: "ok",
                1: "conflict",
                2: "no_monthly",
                4: "invalid",
                8: "no_anchor",
                12: "no_daily",
                16: "ok",
            },
        )

    def test_empty_minute_is_not_first_trade(self):
        n = "X-USDT-SWAP-candlesticks-2025-01.zip"
        lines = [crosscheck.COLUMNS.replace(" ", ",")]
        for i in range(60):
            payload = "99,99,99,99,0,0,0" if i == 0 else "100,100,100,100,1,1,100"
            lines.append(f"X-USDT-SWAP,{payload},{START + i * 60000},1")
        raw = compressed(n, "\n".join(lines))
        r = next(iter(crosscheck.aggregate(n, raw, {"X-USDT-SWAP"}, [])))
        self.assertEqual((r[3], r[10], r[11], r[12]), (99, 0, 1, 100))
        issues = []
        bad = compressed(n, "\n".join(lines).replace("1,1,100,", "1,1,1,", 1))
        partial = next(iter(crosscheck.aggregate(n, bad, {"X-USDT-SWAP"}, issues)))
        self.assertEqual((partial[2], len(issues)), (59, 1))

    def test_missing_window_ranges(self):
        self.assertEqual(
            list(audit.ranges([H, 2 * H, 4 * H])), [(H, 3 * H), (4 * H, 5 * H)]
        )

    def test_catalog_guard(self):
        with self.assertRaises(ValueError):
            collect.get("https://www.okx.com/api/v5/account/balance")
        with self.assertRaises(ValueError):
            collect.get("https://example.com/")


class TimeAndRisk(unittest.TestCase):
    def test_fit_rejects_future_bar(self):
        trades, _, _ = synthetic()
        with self.assertRaises(ValueError):
            engine.fit(trades, -60 * H, 120 * H)

    def test_fit_gap_not_filled(self):
        trades, _, _ = synthetic()
        self.assertEqual(engine.fit(trades, -60 * H, 121 * H)["median"], 0.0)
        del trades[5 * H]
        self.assertIsNone(engine.fit(trades, -60 * H, 121 * H)["median"])

    def test_future_flag_and_volume_do_not_change_intent(self):
        bars, marks, rates = synthetic()
        bars[-2 * H] = bars[-2 * H]._replace(close=101)
        first = engine.path(bars, marks, rates, 0, 4 * H, 0.0, 2)[0][0]
        for t in (-H, 0, H, 2 * H, 3 * H):
            bars[t] = bars[t]._replace(close=40, base=1)
        marks[H] = marks[H]._replace(open=45)
        second = engine.path(bars, marks, rates, 0, 4 * H, 0.0, 2)[0][0]
        self.assertEqual(first, second)
        self.assertEqual(first.position, 4.0)
        self.assertEqual(engine.signal(bars, 0, 3), 0.0)

    def test_gap_stops_at_first_bad_tick(self):
        for i, t, status in (
            (0, -9 * H, "feature_gap"),
            (0, 2 * H, "trade_gap"),
            (1, 3 * H, "mark_gap"),
            (2, 8 * H, "unverified_funding"),
        ):
            data = synthetic()
            del data[i][t]
            ev, s, at = engine.path(*data, 0, 10 * H, 0.0, 2)
            self.assertEqual((s, at, len(ev)), (status, max(0, t), max(0, t // H)))

    def test_no_instant_flip(self):
        bar = synthetic()[0][0]
        self.assertEqual(engine.decide(bar, 4, -1, False)[:3], ("close", -4, -4))
        self.assertEqual(engine.decide(bar, -4, -1, False)[:3], ("hold", 0.0, 0.0))
        self.assertEqual(engine.decide(bar, 0, 1, True)[:3], ("flat", 0.0, 0.0))

    def test_lot_and_participation_reject(self):
        bar = synthetic()[0][0]
        self.assertEqual(
            engine.decide(bar._replace(contracts=100), 0, 1, False)[0], "reject_lot"
        )
        self.assertEqual(
            engine.decide(bar._replace(base=20, contracts=20), 0, 1, False)[0],
            "reject_entry",
        )
        self.assertEqual(
            engine.decide(bar._replace(base=0, contracts=0), 0, 1, False)[0],
            "reject_no_volume",
        )

    def test_unclosed_is_not_zero_pnl(self):
        bars, marks, rates = synthetic()
        bars[-2 * H] = bars[-2 * H]._replace(close=101)
        bars[-H] = bars[-H]._replace(base=1, contracts=1)
        ev, s, at = engine.path(bars, marks, rates, 0, 2 * H, 0.0, 2)
        self.assertEqual((ev[-1].action, s, at), ("reject_exit", "unclosed", H))
        self.assertNotEqual(ev[-1].position, 0)

    def test_rate_paid_before_exit_but_not_on_entry(self):
        for side in (-1, 1):
            trades, marks, rates = synthetic()
            trades[-2 * H] = trades[-2 * H]._replace(close=100 + side)
            rates[H] = 0.002
            ev, s, at = engine.path(trades, marks, rates, 0, 2 * H, 0.0, 2)
            self.assertEqual((s, at), ("ok", None))
            self.assertEqual(ev[0].funding, 0.0)
            self.assertAlmostEqual(ev[1].funding, ev[0].position * 0.2)
            gross, fees, slip, paid, _, net, _ = engine.book(ev, engine.COSTS["base"])
            n = abs(ev[0].position)
            self.assertAlmostEqual(gross, 0.0)
            self.assertAlmostEqual(fees, n * 0.1)
            self.assertAlmostEqual(slip, n * 0.06)
            self.assertAlmostEqual(net, (-fees - slip - paid) / 100)
            self.assertEqual(engine.book(ev, engine.COSTS["fund_debit"])[3], abs(paid))

    def test_mark_pnl_is_independent(self):
        event = {
            "position": 2,
            "delta": 2,
            "open": 100,
            "rate": 0,
            "mark_open": 100,
            "mark_close": 90,
        }
        close = {**event, "position": 0, "delta": -2, "open": 95}
        check = reconcile.reprice([event, close], engine.Cost(0, 0), False)
        self.assertAlmostEqual(check["gross"], -10)
        self.assertAlmostEqual(check["dd_pct"], -0.2)

    def test_bootstrap_resamples_common_clock(self):
        self.assertEqual(
            summary.interval({j: [1.0, 3.0] for j in range(24)}), (2.0, 2.0)
        )
        self.assertEqual(summary.interval({1: [1.0]}), ("", ""))

    def test_pairing_excludes_one_sided_failure(self):
        a = {1: {"status": "ok"}, 2: {"status": "ok"}}
        b = {1: {"status": "unclosed"}, 2: {"status": "ok"}}
        self.assertEqual(summary.paired(a, b), [2])

    def test_offline_policy(self):
        for item in (
            "socket.connect",
            "socket.getaddrinfo",
            "subprocess.Popen",
            "os.system",
        ):
            with self.assertRaises(RuntimeError):
                run.offline(item, None)

    def test_fit_only_needs_training_files(self):
        with tempfile.TemporaryDirectory() as parent:
            root = Path(parent)
            for name in ("cohort", "train"):
                (root / name).symlink_to(INPUTS / name, target_is_directory=True)
            with patch("collect.get", side_effect=AssertionError("network")):
                self.assertEqual(
                    engine.train(root), json.loads((ROOT / "model.json").read_text())
                )
