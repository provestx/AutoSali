import json

import pytest

from autosali.cli import main


@pytest.mark.parametrize(
    "command",
    [
        "--help",
        "replay",
        "preflight",
        "study",
        "archive --all",
        "init-db",
        "watch BTC-USDT-SWAP",
        "reconcile",
        "manage",
        "guard --once",
        "prepare",
    ],
)
def test_cli_no_configuration(command, monkeypatch, tmp_path, capsys):
    for key in (
        "AUTOSALI_ENV",
        "AUTOSALI_DSN",
        "AUTOSALI_RESEARCH_DSN",
        "AUTOSALI_DEMO_UID",
        "AUTOSALI_LIVE_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AUTOSALI_ARCHIVE", str(tmp_path))
    monkeypatch.setenv("AUTOSALI_DEMO_KEY", "never-print")
    monkeypatch.setattr("sys.argv", ["autosali", *command.split()])
    code = main()
    output = capsys.readouterr()
    assert code == (
        0
        if command in ("--help", "replay")
        else 2
        if command in ("study", "preflight", "reconcile")
        else 1
    )
    assert "never-print" not in output.out + output.err
    if command == "replay":
        assert json.loads(output.out)["下单"] == "禁止"


@pytest.mark.parametrize("mode", ["live", "Demo", "0", "1", "simulation", ""])
def test_cli_rejects_non_demo(mode, monkeypatch):
    monkeypatch.setenv("AUTOSALI_ENV", mode)
    monkeypatch.setattr("sys.argv", ["autosali", "watch", "BTC-USDT-SWAP"])
    assert main() == 2
