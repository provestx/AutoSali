"""The only additional version here is a synthetic throwaway import fixture, never published."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from core import ROOT
from distribution import encode_archive
from mac_lab import ProvMO as pm
from mac_lab import model_store as ms
from release_lab import REG

ZIP = ROOT / "releases/ProvMO-0.1.zip"
VERSION = "0.1"
FIXTURE = "99.0.1"
COMMIT = "b9bd541b6ed2d046a96b4b782db5023573b6bf2d"
SAMPLE = "BTC-USDT-SWAP@2024-09-01"


def synthetic(change=None):
    with zipfile.ZipFile(ZIP) as z:
        files = {n: pm._decode(z.read(n)) for n in z.namelist()}
    meta = files.pop("manifest.json")
    meta["version"] = files["model.json"]["version"] = FIXTURE
    if change:
        change(meta, files)
    objects = {name: pm._encode(data) for name, data in files.items()}
    meta["files"] = {
        k: {"bytes": len(v), "sha256": pm._sha(v)} for k, v in objects.items()
    }
    objects["manifest.json"] = pm._encode(meta)
    return encode_archive(objects)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = ms.Store(self.root / "用户 模型")
        self.old = self.root / ".autookx" / "research" / ZIP.name
        self.old.parent.mkdir(parents=True)
        shutil.copyfile(ZIP, self.old)

    def add(self):
        return self.store.import_file(self.old, VERSION)

    def fixture(self, change=None):
        raw = synthetic(change)
        path = self.root / "synthetic.zip"
        path.write_bytes(raw)
        return path, pm._sha(raw)

    def test_legacy_path_read_only(self):
        old = self.old.read_bytes()
        self.assertFalse(self.add()["activated"])
        self.assertEqual(self.add()["state"], "already_present")
        self.assertEqual(old, self.old.read_bytes())
        self.assertEqual(
            self.store.predict(VERSION, SAMPLE), pm.predict("holdout24", SAMPLE)
        )
        self.assertEqual(
            self.store.evaluate(VERSION)["scores"], pm.evaluate("holdout24")
        )
        self.assertEqual(self.store.directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.store._path(VERSION).stat().st_mode & 0o777, 0o600)

    def test_future_version_and_explicit_rollback(self):
        self.add()
        path, pin = self.fixture()
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.store.import_file(path, FIXTURE)
        self.assertFalse(self.store.import_file(path, FIXTURE, pin)["activated"])
        self.assertEqual(self.store.predict(FIXTURE, SAMPLE, pin)["version"], FIXTURE)
        self.assertEqual(self.store.predict(VERSION, SAMPLE)["version"], VERSION)
        self.assertEqual(len(self.store.versions()), 2)
        self.assertFalse(any(r["activated"] for r in self.store.versions()))

    def test_version_comparison_requires_same_panel(self):
        self.add()
        path, pin = self.fixture()
        self.store.import_file(path, FIXTURE, pin)
        diff = self.store.compare_versions(FIXTURE, VERSION, pin)
        self.assertEqual(diff["rows"], 2800)
        self.assertEqual(set(diff["candidate_minus_reference"].values()), {0.0})
        self.assertTrue(diff["no_model_returns"])
        with self.assertRaises(ValueError):
            self.store.compare_versions(VERSION, VERSION)

        def change(meta, data):
            # Shorten only the warmup gap by one hour. The feature and label rows are identical
            # and all scores still match. Different declared clocks must block comparison.
            for item in ("inputs.json", "targets.json"):
                data[item]["start"] += pm.HOUR

        other = ms.Store(self.root / "other")
        other.import_file(ZIP, VERSION)
        path, pin = self.fixture(change)
        other.import_file(path, FIXTURE, pin)
        with self.assertRaisesRegex(ValueError, "评估快照"):
            other.compare_versions(FIXTURE, VERSION, pin)

    def test_offline_review_does_not_create_library(self):
        meta = self.store.review_file(self.old, VERSION)
        self.assertEqual(meta["local_state"], "not_installed")
        self.assertFalse(meta["written"] or self.store.directory.exists())
        self.add()
        review = self.store.review_file(self.old, VERSION)
        self.assertEqual(review["local_state"], "already_present")
        self.assertFalse(review["written"])
        self.store._path(VERSION).write_bytes(b"conflict")
        self.assertEqual(
            self.store.review_file(self.old, VERSION)["local_state"], "conflict"
        )
        self.assertEqual(self.store._path(VERSION).read_bytes(), b"conflict")

    def test_online_review_no_install_and_no_automatic_activation(self):
        with patch.object(ms, "github_bytes", return_value=ZIP.read_bytes()) as get:
            overview = self.store.check_remote(VERSION, COMMIT)
            get.assert_called_once_with(VERSION, COMMIT)
            self.assertFalse(self.store.directory.exists())
            self.assertFalse(overview["written"] or overview["activated"])
            self.assertEqual(overview["commit"], COMMIT)
            self.store.sync(VERSION, COMMIT)
            self.assertEqual(get.call_count, 2)
        self.assertEqual(self.store.details(VERSION)["sha256"], overview["sha256"])

    def test_verified_details_holdout(self):
        self.add()
        card = self.store.details(VERSION)
        trained = pm._decode((REG / "model.json").read_bytes())
        self.assertEqual(card["product"], "AutoSali")
        self.assertEqual(card["fit"], trained["fit"])
        self.assertEqual(card["intercept"], trained["intercept"])
        self.assertEqual([x["weight"] for x in card["features"]], trained["weights"])
        self.assertEqual([x["code"] for x in card["features"]], trained["features"])
        self.assertEqual(len(card["rescored"]["calibration"]), 5)
        self.assertEqual(len(card["rescored"]["blocks"]), 20)
        self.assertEqual(
            card["rescored"]["blocks"][-1]["until_utc"], "2024-12-10T00:00:00Z"
        )
        self.assertEqual(
            card["rescored"]["candidate"], pm.evaluate("holdout24")["candidate"]
        )
        self.assertEqual(card["files"]["model.json"]["bytes"], 1089)
        self.assertFalse(card["activated"])
        self.assertTrue(card["no_model_returns"])

    def test_review_network_interruption_and_local_rollback(self):
        self.add()
        with patch.object(
            ms, "github_bytes", side_effect=subprocess.TimeoutExpired("gh", 60)
        ):
            with self.assertRaises(subprocess.TimeoutExpired):
                self.store.check_remote(VERSION, COMMIT)
            self.assertEqual(self.store.details(VERSION)["version"], VERSION)
            self.assertEqual(len(self.store.versions()), 1)

    def test_review_rejects_spoofed_source_or_evaluation_before_write(self):
        for change in (
            lambda m, d: m["evaluation"]["fit24"].update(usable=23),
            lambda m, d: m["evaluation"]["validation24"].update(error_rate=2.0),
            lambda m, d: m["evaluation"]["validation24"].update(
                from_utc="2024-06-01T00:00:00Z", until_utc="2024-07-31T00:00:00Z"
            ),
            lambda m, d: m["lineage"].update(sources_path="../untrusted"),
            lambda m, d: m["lineage"].update(api="file:///untrusted"),
            lambda m, d: m["signature"].update(label="other"),
            lambda m, d: d["model.json"]["fit"].update(penalize_intercept=True),
        ):
            path, pin = self.fixture(change)
            with self.assertRaises(ValueError):
                self.store.review_file(path, FIXTURE, pin)
        self.assertFalse(self.store.directory.exists())

    def test_offline_after_sync_failure(self):
        self.add()
        with patch.object(ms, "github_bytes", side_effect=OSError("offline")):
            with self.assertRaises(OSError):
                self.store.sync(VERSION, COMMIT)
            self.assertTrue(self.store.verify(VERSION)["verified"])
            self.assertEqual(self.store.predict(VERSION, SAMPLE)["status"], "ok")
        self.assertEqual(len(self.store.versions()), 1)

    def test_bad_hash_on_transport(self):
        with (
            patch.object(ms, "github_bytes", return_value=b"not the release"),
            self.assertRaises(ValueError),
        ):
            self.store.sync(VERSION, COMMIT)
        self.assertEqual(self.store.versions(), [])

    def test_no_network_for_bad_version_or_commit(self):
        with patch.object(ms, "github_bytes") as get:
            for version, commit in (
                (VERSION, "main"),
                ("latest", COMMIT),
                ("../0.1", COMMIT),
                (FIXTURE, COMMIT),
                (VERSION, "-/evil"),
            ):
                with self.assertRaises(ValueError):
                    self.store.sync(version, commit)
            get.assert_not_called()

    def test_incompatible_package_keeps_previous(self):
        self.add()
        for change in (
            lambda m, d: m["compatible"].update(min_reader="2.0.0"),
            lambda m, d: m["compatible"].update(before_reader="1.0.0"),
            lambda m, d: m.update(scope="unknown"),
            lambda m, d: m.update(product="unknown"),
            lambda m, d: m["signature"].update(output={}),
            lambda m, d: d["model.json"].update(features=["bad"]),
            lambda m, d: d["model.json"].update(weights=[0] * 6),
            lambda m, d: d["evaluation.json"].update(positive=0),
            lambda m, d: d["targets.json"]["rows"][0].__setitem__(1, 0),
            lambda m, d: m["lineage"].update(repository="unknown"),
            lambda m, d: m.update(frozen_at_utc="2024-02-01T00:00:00Z"),
        ):
            path, pin = self.fixture(change)
            with self.assertRaises(ValueError):
                self.store.import_file(path, FIXTURE, pin)
        self.assertEqual(len(self.store.versions()), 1)
        self.assertTrue(self.store.verify(VERSION)["verified"])

    def test_old_version_never_replaced(self):
        self.add()
        path, pin = self.fixture()
        self.store.import_file(path, FIXTURE, pin)
        other, other_hash = self.fixture(
            lambda m, d: m.update(frozen_at_utc="2026-12-26T17:56:17Z")
        )
        with self.assertRaisesRegex(ValueError, "冲突"):
            self.store.import_file(other, FIXTURE, other_hash)
        self.assertTrue(self.store.verify(FIXTURE, pin)["verified"])
        self.assertTrue(self.store.verify(VERSION)["verified"])

    def test_no_partial_release_after_interrupted_publication(self):
        self.add()
        path, pin = self.fixture()
        with (
            patch.object(os, "link", side_effect=OSError("test write fault")),
            self.assertRaises(OSError),
        ):
            self.store.import_file(path, FIXTURE, pin)
        self.assertEqual(
            list(self.store.directory.iterdir()), [self.store._path(VERSION)]
        )
        self.assertTrue(self.store.verify(VERSION)["verified"])

    def test_atomic_concurrent_import(self):
        with ThreadPoolExecutor(3) as pool:
            results = list(pool.map(lambda _: self.add(), range(3)))
        self.assertEqual(sum(r["state"] == "imported" for r in results), 1)
        self.assertEqual(len(self.store.versions()), 1)
        self.assertTrue(self.store.verify(VERSION)["verified"])

    def test_tamper_on_disk_is_refused(self):
        self.add()
        dest = self.store._path(VERSION)
        blob = bytearray(dest.read_bytes())
        blob[len(blob) // 2] ^= 1
        dest.write_bytes(blob)
        with self.assertRaises(ValueError):
            self.store.predict(VERSION, SAMPLE)
        with self.assertRaisesRegex(ValueError, "冲突"):
            self.add()
        self.assertEqual(dest.read_bytes(), blob)

    def test_extra_member_or_unparseable_json(self):
        for name in ("../manifest.json", "run.py", "other.json"):
            payload = encode_archive(
                {name: b"{}", **{item: b"{}" for item in ms.FILES}}
            )
            with self.assertRaises(ValueError):
                ms._inspect(payload, FIXTURE, pm._sha(payload))
        for raw in (b'{"a":2,"a":3}', b'{"a":NaN}', b'{"a":Infinity}', b"null"):
            with self.assertRaises(ValueError):
                pm._decode(raw)

    def test_no_links_or_non_private_folders(self):
        link = self.root / "source-link"
        link.symlink_to(self.old)
        with self.assertRaises(ValueError):
            self.store.import_file(link, VERSION)
        self.store.directory.mkdir(mode=0o755)
        self.store.directory.chmod(0o755)
        with self.assertRaises(ValueError):
            self.add()
        self.assertEqual(list(self.store.directory.iterdir()), [])

    def test_nothing_live(self):
        self.add()
        for sample in (
            "BTC-USDT-SWAP@2030-01-01",
            "unknown",
            "../../x",
            "ETH-USDT-SWAP@2026-09-02",
        ):
            with self.assertRaises(ValueError):
                self.store.predict(VERSION, sample)
        missing = self.store.predict(VERSION, "MATIC-USDT-SWAP@2024-09-01")
        self.assertIsNone(missing["probability_up_24h"])

    def test_local_cli(self):
        base = [
            sys.executable,
            "-I",
            "-B",
            "-S",
            str(ROOT / "mac_lab/model_store.py"),
            "--store",
            str(self.store.directory),
        ]
        for tail in (
            ["review", str(self.old), "--version", "0.1"],
            ["import", str(self.old), "--version", "0.1"],
            ["list"],
            ["verify", "--version", "0.1"],
            ["details", "--version", "0.1"],
            ["evaluate", "--version", "0.1"],
            ["predict", "--version", "0.1", SAMPLE],
        ):
            result = subprocess.run(
                base + tail, cwd=self.root, text=True, capture_output=True, check=True
            )
            self.assertTrue(json.loads(result.stdout))
        invalid = subprocess.run(
            base + ["sync", "--version", "0.1", "--commit", "latest"],
            cwd=self.root,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(invalid.returncode, 2)

    def test_builtin_registry_pins(self):
        with self.assertRaises(ValueError):
            pm.registry("0.2")
        self.assertTrue(pm.verify()["metrics_reproduced"])
        self.assertTrue(pm.compare("forward26")["no_model_returns"])
        # A corrupt file invalidates the entire local registry, including non-selected periods.
        d = self.root / "registry" / REG.name
        shutil.copytree(REG, d)
        bad = d / "forward26.targets.json"
        bad.write_bytes(bad.read_bytes() + b" ")
        with (
            patch.object(pm, "__file__", str(self.root / "ProvMO.py")),
            self.assertRaises(ValueError),
        ):
            pm.predict("holdout24", SAMPLE)

    def test_duplicate_hint_refused_before_decode(self):
        blob = io.BytesIO()
        with zipfile.ZipFile(blob, "w") as bundle:
            bundle.writestr("manifest.json", "{}")
            with self.assertWarns(UserWarning):
                bundle.writestr("manifest.json", "{}")
        raw = blob.getvalue()
        with self.assertRaises(ValueError):
            ms._inspect(raw, FIXTURE, pm._sha(raw))
