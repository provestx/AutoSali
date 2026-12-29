"""私仓原始资料在本机的可选定向回归。不需要用户的钥匙串或账户。"""

import copy
import os
from pathlib import Path

import pytest

from autosali.settings import Rejected
from autosali.updates import historical, replay_package
from autosali.updates.payload import decode, read
from autosali.updates.replay_contract import validate

ROOT = os.getenv("AUTOSALI_TEST_HISTORICAL")
pytestmark = pytest.mark.skipif(not ROOT, reason="需私仓 0.2.1 发布数据和 API 只读镜像")


@pytest.fixture(scope="module")
def package():
    def transport(host, path, accept, limit, **kwargs):
        assert host == "api.github.com"
        return read(Path(ROOT) / "mirror" / (path.split("/")[-1] or "ProvMO"), limit)

    src = object.__new__(replay_package.ModelSource)
    src._read = transport
    offer, raw = replay_package.discover(src, download=True)
    assert offer["commit"] == "675f6503284333073bb146d16c96e65feb66286b"
    assert offer["digest"] == "f807d0b114d45add04f79ff11c0830ad5ca7be897af4a5d8db42e5e0e48adf7c"
    docs, result = validate(raw, offer)
    assert result["verified"] == 8
    return docs, raw, offer


def test_vectors(package):
    docs, raw, offer = package
    assert historical.verify(docs) == docs["targets.json"]["vectors"]
    assert replay_package.isolated(raw, offer)["example"] == docs["targets.json"]["vectors"]["all"]
    with pytest.raises(Rejected):
        validate(raw + b"!", offer)


@pytest.mark.parametrize(
    "key", ["now", "horizon", "late", "missing", "continuation", "dual", "unconfirmed", "unknown"]
)
def test_reject(package, key):
    d = package[0]
    row = copy.deepcopy(d["inputs.json"]["vectors"]["all"])
    match key:
        case "now":
            row.update(target_start_ms=1798545600000, as_of_ms=1798545595000)
        case "horizon":
            row["horizon_seconds"] = 180
        case "late":
            row["primary"]["bars"][-1]["ready_ms"] = row["as_of_ms"] - 1
        case "missing":
            row["primary"]["bars"].pop(1)
        case "continuation":
            row["continuation"] = True
        case "dual":
            row["dual"]["complete"][1] = 1
        case "unconfirmed":
            row["secondary"]["bars"][0]["confirmed"] = False
        case "unknown":
            row["order"] = {}
    with pytest.raises(Rejected):
        historical.Replay(d).predict(row)


def test_signed_origin(monkeypatch):
    def transport(host, path, accept, limit, **kwargs):
        raw = read(Path(ROOT) / "mirror" / (path.split("/")[-1] or "ProvMO"), limit)
        if path.startswith("/git/trees/"):
            assert decode(raw)["tree"]
            return raw.replace(b"releases", b"unsigned")
        return raw

    src = object.__new__(replay_package.ModelSource)
    src._read = transport
    with pytest.raises(Rejected):
        replay_package.discover(src)
