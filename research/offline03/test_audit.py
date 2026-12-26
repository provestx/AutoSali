"""Independent probability checks, UI re-encoding, and distribution regressions."""

import base64
import json
import tempfile
import unittest
import zipfile
import zlib
from decimal import Decimal as D
from pathlib import Path

from audit_model import audit, independent_auc, probability, sample
from bundle import archive, safe_name
from core import DAY, ROOT, H, filehash, read_json, sha
from run import check_html


class IndependentTests(unittest.TestCase):
    def test_decimal_trace_from_pages(self):
        row = audit("holdout24", "BTC-USDT-SWAP@2024-09-01")
        self.assertEqual(row, read_json(ROOT / "evidence/sample.json"))
        self.assertEqual(len(row["feature_input_closes"]), 25)
        self.assertEqual(len(row["feature_contributions"]), 6)
        self.assertEqual(row["feature_cutoff"], "2024-08-31T23:00:00Z")
        self.assertEqual(row["strictly_up"], 0)
        self.assertLess(
            abs(D(row["decimal_check"]) - D(str(row["probability_up_24h"]))), D("1e-11")
        )
        for _, _, page in row["feature_input_closes"]:
            self.assertIn(page, row["pages"])

    def test_rank_sum_with_probability_ties(self):
        self.assertEqual(
            independent_auc([(D("0.1"), 1), (D("0.1"), 0), (D("0.3"), 1)]), D("0.75")
        )
        self.assertIsNone(independent_auc([(D("0.3"), 1)]))

    def test_independent_constant_price_neutral_range(self):
        m = json.loads((ROOT / "models/ProvMO-0.1.json").read_bytes(), parse_float=D)
        prob, features = probability([D(5)] * 25, m)
        self.assertTrue(0 < prob < 1)
        self.assertTrue(all(D(v["raw"]) == 0 for v in features))

    def test_gap_and_label_boundary_do_not_leak_into_feature(self):
        t = 2 * DAY
        data = {j: ("10", "20", "1", "page") for j in range(t - 26 * H, t + DAY, H)}
        x, y, feature, label = sample(data, t, True, 0)
        self.assertEqual(len(x), 25)
        self.assertEqual(len(y), 24)
        self.assertNotIn(t - H, x + y)
        self.assertEqual(feature, ["ok", *([20.0] * 25)])
        self.assertEqual(label, ["ok", 10.0, 20.0])
        data[t] = ("90", "10", "1", "page")
        self.assertEqual(sample(data, t, True, 0)[2], feature)
        del data[t + 22 * H]
        self.assertEqual(sample(data, t, True, 0)[3], ["label_gap"])
        del data[t - 2 * H]
        self.assertEqual(sample(data, t, True, 0)[2], ["feature_gap"])
        self.assertEqual(sample(data, t, False, 0)[2], ["insufficient_train"])


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)

    def test_safe_archive_paths(self):
        for member in (
            "../leak",
            "./oops",
            "a/../file",
            "/root",
            "a\\b",
            "local/log",
            "data\nfile",
            ".env",
            ".git/config",
            "__pycache__/x",
        ):
            with self.assertRaises(ValueError):
                safe_name(member)

    def test_archive_deterministic_and_never_overwrites(self):
        file = self.temp / "input.csv"
        file.write_bytes(b"abc\n")
        files = {"data/input.csv": (file, filehash(file))}
        one = archive(self.temp / "one.zip", "AutoSali", files)
        two = archive(self.temp / "two.zip", "AutoSali", files)
        self.assertEqual(one, two)
        with zipfile.ZipFile(self.temp / "one.zip") as z:
            self.assertEqual(
                z.read("AutoSali/SHA256SUMS"),
                (filehash(file) + "  data/input.csv\n").encode(),
            )
        with self.assertRaises(ValueError):
            archive(self.temp / "one.zip", "AutoSali", files)
        file.write_bytes(b"abc")
        with self.assertRaises(ValueError):
            archive(self.temp / "three.zip", "AutoSali", files)

    def test_ledger_encoding_difference_only(self):
        def html(path, payload, level, label="AutoSali"):
            series = base64.b64encode(zlib.compress(payload, level)).decode()
            data = {"phases": {"p": {"timeline": {"BTC@0": {"sign": ["h", series]}}}}}
            path.write_text(
                label
                + '<script id="snapshot" type="application/json">'
                + json.dumps(data)
                + "</script>"
            )
            return path

        a = html(self.temp / "a.html", b"same" * 1024, 1)
        b = html(self.temp / "b.html", b"same" * 1024, 9)
        self.assertIn("decoded", check_html(a, b))
        html(b, b"other", 9)
        with self.assertRaises(ValueError):
            check_html(a, b)
        html(b, b"same" * 1024, 1, label="modified")
        with self.assertRaises(ValueError):
            check_html(a, b)

    def test_ui_script_bound_to_content_security_policy(self):
        file = (ROOT / "ledger.html").read_text(encoding="utf-8")
        code = file.split("<script>", 1)[1].split("</script>", 1)[0]
        policy = base64.b64encode(bytes.fromhex(sha(code.encode()))).decode()
        self.assertIn(f"script-src 'sha256-{policy}'", file)
        self.assertIn("connect-src 'none'", file)
        self.assertEqual(
            code, (ROOT / "ui/ledger.js").read_text(encoding="utf-8").strip()
        )
        self.assertNotIn("<script src=", file)


if __name__ == "__main__":
    unittest.main()
