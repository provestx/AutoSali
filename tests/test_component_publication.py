"""发布命令的真实进程边界。夹具不使用 GitHub、凭证或用户目录。"""

import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import pytest
from test_components import RULE, catalog, extended_package, package, retained_strategy_history

from autosali.updates import components as protocol
from autosali.updates.payload import decode, sha

DOCS = Path("docs/components-v1")
SCHEMA = "8ac0c5bb07f4c8a282cc4fa3c75be52452ad49665d978bf7f7128c5481418b94"


def cli(kind, path, digest, *options, expected="OK"):
    check = subprocess.run(
        [
            sys.executable,
            "-IB",
            "scripts/verify_components.py",
            kind,
            path,
            "--sha256",
            digest,
            *options,
        ],
        check=False,
        capture_output=True,
    )
    assert check.returncode == int(expected != "OK"), check.stderr
    output = decode(check.stdout)
    assert output["code"] == expected and output["ok"] == (expected == "OK"), output
    if output["ok"]:
        assert not output["githubSignatureChecked"] and not output["releaseApproved"]
    return output


def fixture(path, kind, items, rev=1):
    files, message = catalog(kind, items, rev)
    path.mkdir()
    for name, data in files.items():
        (path / name).write_bytes(data)
    return sha(files["catalog.json"]), message


@pytest.mark.parametrize("kind", ["model", "strategy"])
def test_documented_example_has_known_schema_and_cannot_be_released(tmp_path, kind):
    raw = (DOCS / "component.schema.json").read_bytes()
    assert sha(raw) == SCHEMA
    assert decode(raw)["$id"] == "urn:autosali:components:" + protocol.PROTOCOL
    example = DOCS / "examples" / (kind + ".json")
    path = tmp_path / kind
    out = subprocess.check_output(
        [sys.executable, "-IB", "scripts/component_catalog.py", kind, path, example], text=True
    )
    digest = protocol.pin(out, kind)
    assert not cli(kind, path, digest, "--initial")["messageChecked"]
    body = tmp_path / "commit.txt"
    body.write_text(out)
    cli(kind, path, digest, "--initial", "--message-file", body, expected="E_EXAMPLE")


def test_preflight_pins_history_and_rejects_changed_message(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    prior, _ = fixture(old, "model", [package()])
    current, message = fixture(new, "model", [package(), extended_package()], 2)
    body = tmp_path / "commit.txt"
    body.write_text(message)
    opts = ("--previous", old, "--previous-sha256", prior, "--message-file", body)
    assert cli("model", new, current, *opts)["messageChecked"]
    cli("model", new, current, "--initial", expected="E_HISTORY")
    cli("model", new, "a" * 64, *opts, expected="E_TRUST")
    body.write_text(message + "\n" + message)
    cli("model", new, current, *opts, expected="E_PIN")
    (old / "other").touch()
    cli("model", new, current, *opts, expected="E_PATH")


def test_strategy_preflight_requires_all_four_signed_generations(tmp_path):
    root = tmp_path / "strategies"
    git = retained_strategy_history(0)
    for url, data in git.files.items():
        path = root / url.split("/strategies/")[1]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    path = root / "components-v1"
    current, message = fixture(path, "strategy", [asdict(RULE)])
    body = tmp_path / "commit.txt"
    body.write_text(git.record["commit"]["commit"]["message"] + "\n" + message)
    opts = ("--initial", "--message-file", body, "--legacy-root", root)
    assert cli("strategy", path, current, *opts)["messageChecked"]
    (root / "v2" / "manifest.json").write_bytes(b"!")
    cli("strategy", path, current, *opts, expected="E_LEGACY")


@pytest.mark.parametrize("error", ["E_CAPABILITY", "E_CATALOG", "E_PACKAGE"])
def test_reject_unsupported_duplicate_or_invalid_vector(tmp_path, error):
    path = tmp_path / "model"
    obj = package()
    if error == "E_CAPABILITY":
        obj["manifest"]["runtime"] = "untrusted-code"
    elif error == "E_PACKAGE":
        obj["vectors"]["86400"]["expected"]["pUp"] = 1
    digest, _ = fixture(path, "model", [obj, obj] if error == "E_CATALOG" else [obj])
    cli("model", path, digest, "--initial", expected=error)


def test_observation_example_is_verifiable_and_blocked_from_publication(tmp_path):
    raw = (DOCS / "observation.schema.json").read_bytes()
    assert sha(raw) == "831b6ca87614330b91f0fdc6823bd186dc64dc89377efb3c337d11a349653017"
    assert (
        decode(raw)["$id"]
        == "urn:autosali:components:" + protocol.OBSERVATION_PROTOCOL + ":observations"
    )
    example = DOCS / "examples/observation.json"
    path = tmp_path / "model"
    out = subprocess.check_output(
        [sys.executable, "-IB", "scripts/component_catalog.py", "model", path, example], text=True
    )
    digest = protocol.pin(out, "model")
    report = cli("model", path, digest, "--initial")
    assert report["protocol"] == "1.1.0" and not report["messageChecked"]
    body = tmp_path / "commit.txt"
    body.write_text(out)
    cli("model", path, digest, "--initial", "--message-file", body, expected="E_EXAMPLE")


def test_bounded_strategy_catalog(tmp_path):
    from test_demo_modules import entry
    from test_explore_transport import PROFILE

    from autosali.abi.explore import FIXED
    from autosali.strategies import modules as m
    from autosali.strategies.contract import encode

    row = entry("bounded-test")
    row["policy"].update(maxPositions=1, floorBps=0)
    row["module"].update(
        policySha256=sha(encode(row["policy"])),
        requires=sorted(m.FEATURES | {m.BOUNDED}),
        sizing=[m.DEFAULT],
    )
    path = tmp_path / "new"
    digest, _ = fixture(path, "strategy", [row["policy"]])
    base = dict(scope="okx-demo", entries=[row], revoked=[], revision=1)
    (path / "modules.json").write_bytes(encode(dict(base, schema="strategy.registry.v1")))
    grant = dict(
        schema="okx-demo.explore.v1",
        scope="okx-demo",
        issuer="strategy",
        parent=sha(encode(row["module"])),
        first=1,
        until=2,
        operations=FIXED,
        maxGrossBps=400,
        maxDeficitBps=60,
        maxAdds=0,
        review=dict(PROFILE, perSymbolBps=400),
    )
    for change in (
        {},
        {"maxAdds": 1},
        {"inventory": {}},
        {"operations": ["explore.open", "size.elastic"]},
        {"maxGrossBps": 399},
        {"review": dict(PROFILE, perSymbolBps=399)},
        {"parent": "a" * 64},
    ):
        doc = dict(base, schema="explore.registry.v1", entries=[grant | change])
        (path / "explore.json").write_bytes(encode(doc))
        cli("strategy", path, digest, "--initial", expected="E_MODULE" if change else "OK")
