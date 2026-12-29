"""独立模拟通道只接受签名索引指明的兼容前版，禁止遇错逐版试装。"""

import json
import os
from pathlib import Path

import pytest

from autosali.settings import Rejected
from autosali.updates import deployment, replay_package
from autosali.updates.payload import read, sha

V2 = "provmo.simulation.bcd.index.v2"


class Releases:
    """用未绑定模型版本的新修订核对发现规则，不使用私仓数据。"""

    def __init__(self):
        self.items = []
        self.indexes = {}
        for i in (7, 8):
            tag = f"v4.2.8-r{i}"
            oid = str(i) * 40
            self.items.append(
                {
                    "tag_name": tag,
                    "target_commitish": oid,
                    "draft": False,
                    "prerelease": True,
                    "author": {"id": 306046961},
                }
            )
            build = tag[1:].replace("-r", "-simulation-r")
            stem = "ProvMO-" + build
            self.indexes[oid] = {
                "schema": V2 if i == 7 else "provmo.simulation.bcd.index.v99",
                "revision": i,
                "product": "ProvMO",
                "version": "4.2.8",
                "build": build,
                "filename": stem + ".zip",
                "bytes": 3,
                "horizon_seconds": 900,
                "sha256": sha(b"zip"),
                "files": {
                    stem + ext: sha(b"zip") for ext in (".zip", ".weights.json", ".manifest.json")
                },
                "auto_install": False,
                "live_enabled": False,
                "execution_enabled": False,
                "realtime_inference": True,
                "environment": "okx-demo",
                "valid_from_ms": 1,
                "valid_until_ms": 2,
            }
        self.rollback = {
            "commit": "7" * 40,
            "index_sha256": sha(json.dumps(self.indexes["7" * 40]).encode()),
        }
        self.indexes["8" * 40]["rollback"] = self.rollback

    def identity(self):
        return True

    def _read(self, *args):
        return json.dumps(self.items).encode()

    def _json(self, path):
        ref = path.split("/")[-1]
        if path.startswith("/commits/"):
            return ref
        return {"ref": "refs/tags/" + ref, "object": {"type": "commit", "sha": ref[-1] * 40}}

    def _tree(self, oid):
        self.current = oid
        return {
            name: {"type": "tree", "mode": "040000", "sha": oid}
            for name in ("releases", "simulation", "4.2.8-r" + oid[0])
        }

    def _file(self, name, limit):
        return {"size": 3, "name": name}

    def _blob(self, entry):
        if entry["name"].endswith(".zip"):
            assert self.current == "7" * 40
            return b"zip"
        return json.dumps(self.indexes[self.current]).encode()


@pytest.mark.parametrize(
    "fault", ["ok", "digest", "tag", "absent", "source", "privilege", "signature"]
)
def test_compatible_revision(monkeypatch, fault):
    def verify(oid):
        if fault == "signature" and oid == "8" * 40:
            raise Rejected("签名异常")
        return oid, oid

    monkeypatch.setattr(replay_package, "verified_commit", verify)
    monkeypatch.setattr(replay_package, "DEPLOYMENT_INDEXES", frozenset({V2}))
    src = Releases()
    if fault == "ok":
        offer, raw = replay_package.discover(src, download=True, deployment=True)
        assert (offer["commit"], offer["revision"], raw) == ("7" * 40, 7, b"zip")
        return
    if fault == "digest":
        src.rollback["index_sha256"] = "0" * 64
    elif fault == "tag":
        src.items[0]["tag_name"] = "v4.2.8-r6"
    elif fault == "absent":
        src.items.pop(0)
    elif fault == "source":
        src.items[0]["author"]["id"] = 0
    elif fault == "privilege":
        src.indexes["8" * 40]["live_enabled"] = True
    with pytest.raises(Rejected):
        replay_package.discover(src, download=True, deployment=True)


@pytest.mark.skipif(not os.getenv("AUTOSALI_TEST_FALLBACK"), reason="需两次发布后的只读 API 镜像")
def test_signed_compatibility(monkeypatch):
    root = Path(os.environ["AUTOSALI_TEST_FALLBACK"]) / "mirror"

    def transport(host, path, accept, limit, **kwargs):
        assert host == "api.github.com"
        return read(root / (path.split("/")[-1] or "ProvMO"), limit)

    src = object.__new__(replay_package.ModelSource)
    src._read = transport
    monkeypatch.setattr(replay_package, "DEPLOYMENT_INDEXES", frozenset({V2}))
    offer, raw = replay_package.discover(src, download=True, deployment=True)
    assert offer["commit"] == "08c1270c8bbcc197420e30f387314a647ee43aba"
    assert offer["digest"] == "da1a44dded156a531c9e6f7133a6d438c7d47f8a4f8f1ecfc03abc2bc07c6b98"
    assert deployment.verify(raw, offer, offer["first"])["verified"] == 8
    with pytest.raises(Rejected):
        deployment.verify(raw, offer, offer["until"])
