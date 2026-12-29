"""双周期安装只回放权限内提供的纯数据包，不需要网络或凭证。"""

import os
from pathlib import Path

import pytest

from autosali import demo_experiment as daily
from autosali import demo_three as three
from autosali.local import exclusive
from autosali.settings import Rejected
from autosali.updates import unified
from autosali.updates.manager import Manager

INSTALL = {"op": "installUnified", "channel": "model", "confirmed": True}
WITHDRAW = {**INSTALL, "op": "withdrawUnified"}


def fake_source(monkeypatch, index, raw):
    seen = []

    class Source:
        def identity(self):
            return True

        def _read(self, host, path, media, limit):
            assert host == unified.API and media == unified.RAW
            assert path.startswith("/contents/research/unified/candidate/")
            assert path.endswith("?ref=" + unified.COMMIT)
            seen.append(path)
            return index if "/current.json?" in path else raw

    monkeypatch.setattr(unified, "ModelSource", Source)
    return seen


def test_untrusted_channel_preserves_state(monkeypatch, tmp_path):
    m = Manager(tmp_path, tmp_path)
    m.commit("model", "fixture", unified="disabled")
    initial = m.index.read_bytes()
    seen = fake_source(monkeypatch, b"{}", b"")
    for req in ({**INSTALL, "confirmed": False}, {**INSTALL, "url": "fixture"}, INSTALL):
        with pytest.raises(Rejected):
            m.execute(req)
    assert len(seen) == 1 and initial == m.index.read_bytes()
    with pytest.raises(Rejected, match="24 小时预测已停用"):
        daily._weights(tmp_path)
    with pytest.raises(Rejected):
        three.load(tmp_path)


def install_fixture(monkeypatch, home):
    folder = Path(os.environ["TEST_PROVMO_UNIFIED"])
    seen = fake_source(
        monkeypatch, (folder / "current.json").read_bytes(), (folder / unified.NAME).read_bytes()
    )
    m = Manager(home, home)
    m.execute(INSTALL)
    assert m.report()["unifiedBuild"] == unified.BUILD
    assert len(seen) == 2
    return seen, m


@pytest.mark.skipif(not os.environ.get("TEST_PROVMO_UNIFIED"), reason="仅私有双周期夹具")
def test_unified_modes_recovery_and_integrity(monkeypatch, tmp_path):
    seen, m = install_fixture(monkeypatch, tmp_path)
    daily.check_model(tmp_path)
    weights = daily._weights(tmp_path)
    assert weights["version"] == "0.1"
    fixed = three.load(tmp_path)
    assert fixed["family"] + " " + fixed["version"] == three.MODEL
    if package := os.environ.get("TEST_PROVMO_THREE_ZIP"):
        assert fixed == three.load_bytes(Path(package).read_bytes())
    with exclusive(tmp_path, unified.LOCK), pytest.raises(Rejected):
        m.execute(WITHDRAW)
    m.execute(WITHDRAW)
    with pytest.raises(Rejected):
        three.load(tmp_path)
    with pytest.raises(Rejected):
        daily.check_model(tmp_path)
    m.execute(INSTALL)
    assert fixed == three.load(tmp_path) and len(seen) == 2
    (m.space / "unified" / unified.NAME).write_bytes(b"bad")
    assert m.report()["unifiedDamaged"]
    with pytest.raises(Rejected):
        three.load(tmp_path)
    with pytest.raises(Rejected):
        daily.check_model(tmp_path)
    m.execute(WITHDRAW)
    assert unified.state(tmp_path) == "disabled"


def test_one_verified_package_selects_both_horizons_without_fetch(tmp_path, monkeypatch):
    m = Manager(tmp_path, tmp_path)
    m.commit("model", "离线测试", unified=unified.PACKAGE)
    heads = {"daily": object(), "3m": object()}
    monkeypatch.setattr(unified, "cached", lambda home: heads)
    assert daily._weights(tmp_path) is heads["daily"]
    assert three.load(tmp_path) is heads["3m"]
    m.execute(WITHDRAW)
    with pytest.raises(Rejected):
        daily._weights(tmp_path)
    with pytest.raises(Rejected):
        three.load(tmp_path)
    m.execute(INSTALL)
    assert daily._weights(tmp_path) is heads["daily"]
    assert three.load(tmp_path) is heads["3m"]
