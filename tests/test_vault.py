from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_account import CONFIG, KEYS

from autosali import vault
from autosali.okx.account import verify_config
from autosali.okx.wire import Rejected


def test_only_read_key():
    assert verify_config(CONFIG, KEYS.uid, read_only_key=True) is False
    for perm in ("read_only,trade", "read_only,withdraw", "trade", "", None):
        with pytest.raises(Rejected):
            verify_config({**CONFIG, "perm": perm}, KEYS.uid, read_only_key=True)


@pytest.mark.parametrize(
    "fail,choice,saved", [(False, "SAVE", True), (False, "", False), (True, "SAVE", False)]
)
def test_vault_verifies_before_consent(fail, choice, saved, monkeypatch, capsys):
    answers = iter(["1", choice])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    parts = [KEYS.uid, KEYS.key, KEYS.secret, KEYS.passphrase]
    monkeypatch.setattr(vault.getpass, "getpass", Mock(side_effect=parts))
    monkeypatch.setattr(vault, "verify", Mock(side_effect=Rejected("检查未通过") if fail else None))
    store = Mock()
    if fail:
        with pytest.raises(Rejected):
            vault.configure(store)
    else:
        vault.configure(store)
    assert store.set_password.called is saved
    if saved:
        store.get_password.return_value = store.set_password.call_args.args[2]
        assert vault.load(store) == KEYS
    output = capsys.readouterr().out
    assert not any(p in output for p in parts[1:])


def test_fail_closed_vault_and_private_check(monkeypatch):
    for value in [None, "[]", "{}", "not-json", "[1,2,3,4]"]:
        with pytest.raises(Rejected):
            vault.load(Mock(get_password=Mock(return_value=value)))
    monkeypatch.setattr(
        vault, "preflight", lambda r: SimpleNamespace(trade_permission=False, pending_review=False)
    )

    async def mismatch(reader):
        assert reader.read_only_key
        return {"待核实": True, "余额匹配": False}

    monkeypatch.setattr(vault, "reconcile", mismatch)
    with pytest.raises(Rejected):
        vault.verify(KEYS)
    monkeypatch.setenv("AUTOSALI_ENV", "live")
    with pytest.raises(Rejected):
        vault.configure(Mock())
