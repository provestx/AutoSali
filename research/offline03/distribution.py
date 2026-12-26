"""Deterministic data-only transfer payload. Does not install, fetch or activate anything."""

from io import BytesIO
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from core import read_json, require, save
from mac_lab import ProvMO as ml
from release_lab import REG


def encode_archive(objects):
    blob = BytesIO()
    with ZipFile(blob, "w", compression=ZIP_STORED) as z:
        for name, content in sorted(objects.items()):
            info = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100600 << 16
            z.writestr(info, content)
    return blob.getvalue()


def release(registry, dest):
    reader = read_json(registry / "manifest.json")
    model = read_json(registry / "model.json")
    held = "holdout24"
    parts = {
        "model.json": "model.json",
        "inputs.json": held + ".inputs.json",
        "targets.json": held + ".targets.json",
        "evaluation.json": held + ".metrics.json",
    }
    files = {k: (registry / v).read_bytes() for k, v in parts.items()}
    # One historical evaluation snapshot travels with the model. The full inputs,
    # training labels and every source-page digest stay in the pinned research bundle.
    stamp = reader["frozen_at_utc"]
    meta = {
        "schema": "autosali.offline.probability.v1",
        "product": "AutoSali",
        "name": reader["name"],
        "version": reader["version"],
        "frozen_at_utc": stamp,
        "scope": "offline_history_only",
        "compatible": {
            "min_reader": "1.0.0",
            "before_reader": "2.0.0",
            "min_python": "3.10",
            "format": "json",
            "adapter": "research-only",
        },
        "algorithm": model["kind"],
        "features": model["features"],
        "signature": reader["signature"],
        "dependencies": ["Python standard library"],
        "part": held,
        "evaluation": reader["evaluation"],
        "lineage": {
            "source": "OKX public 1H history-candles",
            "api": "https://www.okx.com/api/v5/market/history-candles",
            "repository": "provestx/autookx",
            "branch": "research/offline-okx-03",
            "training_commit": reader["training_commit"],
            "source_commit": reader["source_commit"],
            "evaluation_commit": reader["evaluation_commit"],
            "snapshot_sha256": reader["data_version"],
            "training_inputs_sha256": model["fit"]["x_sha256"],
            "training_targets_sha256": model["fit"]["y_sha256"],
            "sources_sha256": reader["files"]["sources.json"]["sha256"],
            "sources_path": "research/offline03/mac_lab/registry/ProvMO-0.1/sources.json",
            "raw_index_path": "research/offline03/INPUTS.json",
        },
        "files": {
            name: {"bytes": len(buf), "sha256": ml._sha(buf)}
            for name, buf in files.items()
        },
    }
    require(
        meta["files"]["model.json"]["sha256"] == reader["model_sha256"],
        "transfer model mismatch",
    )
    files["manifest.json"] = ml._encode(meta)
    raw = encode_archive(files)
    base = meta["name"] + "-" + meta["version"]
    save(dest / (base + ".zip"), raw)
    save(dest / (base + ".manifest.json"), files["manifest.json"])
    pin = ml._sha(raw)
    save(dest / (base + ".sha256"), (pin + "  " + base + ".zip\n").encode())
    return pin


if __name__ == "__main__":
    from core import LOCAL

    target = LOCAL / "release-preview"
    require(not target.exists(), "generate only into a new directory")
    print(release(REG, target))
