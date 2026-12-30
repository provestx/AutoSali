"""模拟发行目录、旧版安装记录。无网络、账户或真实模型。"""

import json
from zipfile import ZipFile

import pytest
from test_deployment_discovery import Releases
from test_update import candidate

from autosali.settings import Rejected
from autosali.updates import manager, replay_package
from autosali.updates.manager import Manager, inventory


class Paged(Releases):
    def __init__(self, case):
        super().__init__()
        self.paths = []
        self.case = case

    def _read(self, host, path, accept, limit):
        self.paths.append(path)
        front = [{"draft": False, "tag_name": f"other-{i}"} for i in range(20)]
        if self.case == "anchor":
            front[-1] = self.items[1]
        if path == "/releases?per_page=20" or self.case == "repeat":
            return json.dumps(front).encode()
        assert path == "/releases?per_page=20&page=2"
        return json.dumps(self.items[:1] if self.case == "anchor" else self.items).encode()


@pytest.mark.parametrize("case", ["anchor", "other", "repeat"])
def test_deployment_beyond_first_page(monkeypatch, case):
    src = Paged(case)
    monkeypatch.setattr(replay_package, "verified_commit", lambda oid: (oid, oid))
    if case == "repeat":
        with pytest.raises(Rejected, match="重复"):
            replay_package.discover(src, deployment=True)
        assert len(src.paths) == 2
        return
    offer, raw = replay_package.discover(src, deployment=True, download=True)
    assert raw == b"zip" and offer["revision"] == 7 and offer["prerelease"] is True
    assert "/releases?per_page=20&page=2" in src.paths


def test_rollback_version_is_bound_to_target_inventory(tmp_path, monkeypatch):
    with ZipFile(candidate(tmp_path, "0.6.7")) as z:
        z.extractall(tmp_path)
    target = tmp_path / "AutoSali-0.6.7"
    m = object.__new__(Manager)
    m.home = tmp_path
    m.progress = lambda *a: None
    m.state = {
        "previousSoftware": {"path": str(target), "version": "0.6.8", "hash": inventory(target)}
    }
    monkeypatch.setattr(
        manager, "local_database", lambda *a, **kw: pytest.fail("版本冲突不应进入数据库")
    )
    with pytest.raises(Rejected, match="版本"):
        m.revert_app()


@pytest.mark.parametrize("bad_page", ["draft", "overlap", "bad_status", "signature"])
def test_deployment_pagination_cannot_hide_invalid_source(monkeypatch, bad_page):
    src = Paged("other")
    read = src._read

    def page(*args):
        if bad_page == "draft":
            return json.dumps([{"draft": True} for _ in range(20)]).encode()
        if bad_page == "overlap" and args[1].endswith("page=2"):
            return json.dumps([{"draft": False, "tag_name": "other-19"}, *src.items]).encode()
        return read(*args)

    src._read = page
    if bad_page == "bad_status":
        src.items[1]["prerelease"] = "false"

    def verified(oid):
        if bad_page == "signature" and oid == "8" * 40:
            raise Rejected("签名异常")
        return oid, oid

    monkeypatch.setattr(replay_package, "verified_commit", verified)
    with pytest.raises(Rejected):
        replay_package.discover(src, deployment=True, download=True)
