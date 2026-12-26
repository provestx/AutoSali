"""Constructed fixtures only, excluded from empirical results."""

import gzip
import json
import tempfile
import unittest
from pathlib import Path

from accounting import carry_waits, metrics, reconcile
from core import PARTS, SPAN, H, ms, sha, url_price
from market import Bar, bar, compare, price_series
from phase import check_model
from quality import gaps
from simulation import State, feature, fit, intent, play, step

START = ms("2024-07-01")
SYM = "ETH-USDT-SWAP"


def mock(price, base=2_000_000.0):
    return Bar(price, price, price, price, base * 10, base, base * price)


def frame(n=1):
    clocks = range(-26, 120 * n)
    prices = {START + i * H: mock(10.0 + i / 100) for i in clocks}
    marks = {t: Bar(b.open, b.high, b.low, b.close) for t, b in prices.items()}
    rates = {t: 0.0002 for t in prices if t % (8 * H) == 0}
    return prices, marks, rates


def replay(panel, n=1, threshold=0.0):
    return play(*panel, START, START + n * SPAN, threshold)


def blocked(n=2):
    p = frame(n)
    for j in (117, 118):
        t = START + j * H
        p[0][t] = mock(p[0][t].close, 100)
    return p


class Clock(unittest.TestCase):
    def test_calendars_and_purge(self):
        prev = None
        for p in PARTS.values():
            if prev is not None:
                self.assertGreaterEqual(p.start, prev)
            prev = p.stop
            if p.warm:
                self.assertGreaterEqual(p.first - PARTS[p.training].stop, 26 * H)
                self.assertEqual(p.stop - p.first, len(p.windows) * SPAN)
        self.assertEqual(PARTS["forward26"].start, ms("2026-08-31T16:00:00"))
        self.assertLess(PARTS["forward26"].stop, ms("2026-09-22T16:00:00"))

    def test_25_prices_required(self):
        p = frame()
        self.assertEqual(feature(p[0], START), 9.98 / 9.74 - 1)
        del p[0][START - 15 * H]
        self.assertEqual(replay(p).status, "feature_gap")

    def test_current_and_previous_hour_do_not_define_decision(self):
        p = frame()
        a = replay(p).events[0]
        p[0][START - H] = mock(1000, 1)
        p[0][START] = mock(130, 1)
        b = replay(p).events[0]
        self.assertEqual(a[:7], b[:7])
        self.assertNotEqual(a.fill, b.fill)

    def test_future_mutation_preserves_prefix(self):
        p = frame()
        expected = replay(p).events[:71]
        p[0][START + 71 * H] = mock(1000.0)
        p[1][START + 71 * H] = mock(1500.0)
        p[2][START + 72 * H] = 1.0
        self.assertEqual(expected, replay(p).events[:71])

    def test_training_grid(self):
        p = frame()[0]
        sample = {t: b for t, b in p.items() if t >= START}
        self.assertEqual(fit(sample, START, START + SPAN)["usable"], 94)
        with self.assertRaisesRegex(ValueError, "boundary"):
            fit(p, START, START + SPAN)

    def test_insufficient_coverage(self):
        x = fit({}, START, START + SPAN)
        self.assertIsNone(x["median"])
        self.assertEqual(replay(frame(), threshold=None).status, "insufficient_train")

    def test_wrong_training_interval(self):
        p = PARTS["fit24"]
        invalid = {
            "from": "2024-01-01T00:00:00Z",
            "until": "2024-06-30T00:00:00Z",
            "models": {
                SYM: {"expected": p.hours - 26, "usable": p.hours - 26, "median": 0.05}
            },
        }
        with self.assertRaisesRegex(ValueError, "model origin"):
            check_model(invalid, "validation24", [SYM])

    def test_rate_header_and_extra_events(self):
        p = frame()
        p[2][START + 3 * H] = -0.001
        self.assertLess(replay(p).events[3].funding, 0.0)
        del p[2][START + 8 * H]
        self.assertEqual(replay(p).status, "unverified_funding")
        self.assertEqual(len(replay(p).events), 8)

    def test_mismatched_or_absent_funding(self):
        self.assertEqual(compare("0", "0.0"), "ok")
        self.assertEqual(compare("0.1", "0.2"), "conflict")
        self.assertEqual(compare("", ""), "no_anchor")
        self.assertEqual(compare("invalid", "0."), "invalid")
        self.assertEqual(compare("0.1", ""), "no_monthly")

    def test_gaps_stop_paths(self):
        for i, reason in ((0, "trade_gap"), (1, "mark_gap")):
            panel = frame()
            del panel[i][START + 18 * H]
            self.assertEqual(replay(panel).status, reason)
            self.assertEqual(
                list(gaps({H, 2 * H, 5 * H})), [(H, 3 * H, 2), (5 * H, 6 * H, 1)]
            )

    def test_isolated_intervals_have_no_peeking(self):
        p = frame(2)
        base = replay(p, 2).events
        del p[1][START + 121 * H]
        self.assertEqual(base[:121], replay(p, 2).events)


class Market(unittest.TestCase):
    def test_corrupt_candles(self):
        row = ["0", "5", "6", "4", "5", "10", "1", "5", "1"]
        for field, value in (
            (8, "0"),
            (1, "nan"),
            (5, "-1"),
            (3, "9"),
            (4, "0"),
            (7, "8"),
            (6, "0"),
        ):
            bad = row.copy()
            bad[field] = value
            with self.assertRaises(ValueError):
                bar(bad, "trade")

    def test_page_rejects_malformed_clock_and_truncation(self):
        period = PARTS["forward26"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            f = root / (SYM + ".mark.jsonl.gz")
            for seq in ([0], [1, 1], [1, 2], [-1]):
                raw = json.dumps(
                    {
                        "code": "0",
                        "data": [
                            [str(period.stop - i * H), "5", "6", "4", "5", "1"]
                            for i in seq
                        ],
                    }
                )
                meta = {
                    "url": url_price("mark", SYM, period.stop, 300),
                    "bytes": len(raw),
                    "sha256": sha(raw.encode()),
                    "body": raw,
                }
                f.write_bytes(gzip.compress((json.dumps(meta) + "\n").encode()))
                with self.assertRaises(ValueError):
                    price_series(root, "forward26", SYM, "mark")

    def test_source_tamper_is_detected(self):
        period = PARTS["forward26"]
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / (SYM + ".trade.jsonl.gz")
            meta = {
                "url": url_price("trade", SYM, period.stop, 300),
                "bytes": 2,
                "sha256": "0" * 64,
                "body": "{}",
            }
            f.write_bytes(gzip.compress(json.dumps(meta).encode()))
            with self.assertRaisesRegex(ValueError, "digest"):
                price_series(f.parent, "forward26", SYM, "trade")


class Ledger(unittest.TestCase):
    def test_zero_trade_lot_and_volume(self):
        self.assertEqual(intent(mock(6000), 0, 1, False)[0], "reject_lot")
        self.assertEqual(intent(mock(1, 0), 0, 1, False)[0], "reject_no_volume")
        self.assertEqual(intent(mock(500, 5), 0, -1, False)[0], "reject_entry")
        self.assertEqual(intent(mock(10), 1, -1, False)[:3], ("close", -1, -1))

    def test_zero_current_volume_on_fill(self):
        p = frame()
        p[0][START] = mock(10, 0)
        self.assertEqual(replay(p).status, "unconfirmed_fill")

    def test_no_fill_counts_as_zero(self):
        path = replay(frame(), threshold=1.0)
        out, _ = metrics(SYM, 0, "median", "reset", START, START + SPAN, path)
        self.assertEqual((out["net_bp"], out["fills"], out["status"]), (0.0, 0, "ok"))

    def test_capacity_inclusive(self):
        self.assertEqual(intent(mock(10, 500000), 0, 1, False)[0], "open")
        self.assertEqual(intent(mock(10, 499999), 0, 1, False)[0], "reject_entry")

    def test_unclosed_never_counts_as_flat(self):
        path = replay(blocked())
        out, _ = metrics(SYM, 0, "sign", "reset", START, START + SPAN, path)
        self.assertIsNone(out["net_bp"])
        self.assertIsNotNone(out["marked_bp"])
        self.assertGreater(out["residual_usdt"], 0)
        self.assertEqual(out["blocked_boundaries"], 1)
        old, _ = metrics(SYM, 0, "sign", "reset", START, START + SPAN, path, old=True)
        self.assertIsNone(old["marked_bp"])

    def test_blocked_priority_and_funding(self):
        p = blocked()
        path = replay(p, 2)
        self.assertEqual(path.status, "ok")
        end, retry, clear, next_event = path.events[119:123]
        self.assertEqual(
            (end.action, retry.action, clear.action, next_event.action),
            ("reject_exit", "reject_exit", "close", "open"),
        )
        self.assertEqual(end.t, clear.retry_since)
        self.assertIsNone(next_event.retry_since)
        self.assertGreater(retry.funding, 0.0)
        waits = list(carry_waits(path.events))
        self.assertEqual(len(waits), 1)
        self.assertEqual(waits[0][4:6], (2, 1))
        self.assertAlmostEqual(waits[0][7], retry.funding)
        self.assertEqual(path.events[:120], replay(p).events)

    def test_pending_across_multiple_boundaries(self):
        p = blocked()
        for j in range(117, 240):
            p[0][START + j * H] = mock(10 + j / 100, 10)
        path = replay(p, 2)
        waits = list(carry_waits(path.events))
        self.assertEqual(path.status, "unclosed")
        self.assertEqual(len(waits), 1)
        self.assertEqual(waits[0][4:6], (120, 0))
        self.assertEqual(path.events[-1].retry_since, path.events[119].t)
        out, _ = metrics(SYM, -1, "sign", "carry", START, START + 2 * SPAN, path)
        self.assertEqual((out["blocked_boundaries"], out["crossings"]), (2, 1))

    def test_funding_at_exit_and_no_same_hour_reversal(self):
        state = State()
        b = mock(10)
        a = step(state, START, -0.2, 0.1, False, b, b, b, 0.1)
        self.assertEqual(a.funding, 0)
        self.assertLess(a.fill, 10)
        e = step(state, START + H, 0.2, 0.1, False, b, b, b, 0.001)
        self.assertLess(e.funding, 0)
        self.assertEqual(e.position, 0)
        self.assertGreater(e.fill, 10)

    def test_mark_vs_cash(self):
        events = replay(blocked(), 2).events
        self.assertLess(reconcile(events, START, START + 2 * SPAN)[1], 1e-7)
        for name in ("fill", "position", "fee", "equity", "slip", "funding"):
            bad = events.copy()
            bad[0] = bad[0]._replace(**{name: getattr(bad[0], name) + 1})
            with self.assertRaises(ValueError):
                reconcile(bad, START, START + 2 * SPAN)
