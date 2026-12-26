from unittest.mock import Mock

import pytest

from autosali import vault
from autosali.okx.wire import DemoKeys, Rejected, check_environment
from autosali.settings import data_home, setting
from autosali.store import database, namespace


def test_home_and_service(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTOSALI_HOME", raising=False)
    monkeypatch.delenv("AUTOOKX_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert (
        data_home() == tmp_path / ".autosali" and vault.service() == "local.autosali.demo.readonly"
    )
    old = tmp_path / ".autookx"
    old.mkdir()
    assert data_home() == old and vault.service() == "local.autookx.demo.readonly"
    store = Mock()
    store.get_password.return_value = '["123","fixture","only","offline"]'
    assert vault.load(store).uid == "123"
    store.get_password.assert_called_once_with(vault.LEGACY_SERVICE, vault.SLOT)
    assert not store.set_password.called
    (tmp_path / ".autosali").mkdir()
    with pytest.raises(Rejected):
        data_home()
    monkeypatch.setenv("AUTOOKX_HOME", str(old))
    assert data_home() == old
    monkeypatch.setenv("AUTOSALI_HOME", str(tmp_path / ".autosali"))
    with pytest.raises(Rejected):
        data_home()


@pytest.mark.parametrize("suffix", ["ENV", "BASE_URL", "WS_URL", "LIVE_KEY"])
def test_old_live_overrides_stay_blocked(monkeypatch, suffix):
    monkeypatch.setenv("AUTOSALI_ENV", "demo")
    monkeypatch.setenv("AUTOOKX_" + suffix, "live")
    with pytest.raises(Rejected):
        check_environment()


def test_old_settings_no_mixed_keys(monkeypatch):
    monkeypatch.setenv("AUTOOKX_ENV", "demo")
    monkeypatch.setenv("AUTOOKX_ARCHIVE", "test-archive")
    assert setting("ARCHIVE") == "test-archive"
    for key, value in zip(
        ("UID", "KEY", "SECRET", "PASSPHRASE"), ("123", "fixture", "only", "offline")
    ):
        monkeypatch.setenv("AUTOOKX_DEMO_" + key, value)
    assert DemoKeys.from_env().uid == "123"
    monkeypatch.setenv("AUTOSALI_DEMO_UID", "456")
    with pytest.raises(Rejected):
        DemoKeys.from_env()


def test_old_database_namespace_accepted(pg_db):
    _, dsn, schema = pg_db
    old = schema.replace("autosali", "autookx")
    import psycopg
    from psycopg import sql

    try:
        with database(dsn, schema=old) as db:
            assert db.execute("SELECT count(*) FROM revisions").fetchone() == (3,)
    finally:
        with psycopg.connect(dsn) as db:
            db.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(old)))
    ambiguous = Mock()
    ambiguous.execute.return_value.fetchall.return_value = [("autosali",), ("autookx",)]
    with pytest.raises(Rejected):
        namespace(ambiguous)
