from __future__ import annotations

import sqlite3

import pytest

from costflow.db import Database
from costflow.services.cache import DevicePreferences


@pytest.mark.parametrize("device_only", [True, False])
def test_retired_translation_migration_preserves_unrelated_data(tmp_path, device_only):
    path = tmp_path / "upgrade.db"
    with sqlite3.connect(path) as connection:
        connection.executescript("""
            CREATE TABLE translation_cache (src_hash TEXT, dst_text TEXT);
            INSERT INTO translation_cache VALUES ('hash', 'old translation');
            CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);
            INSERT INTO settings VALUES ('local_ai_model', 'retired');
            INSERT INTO settings VALUES ('cloud.endpoint', 'keep');
            CREATE TABLE business_sentinel (value TEXT);
            INSERT INTO business_sentinel VALUES ('unchanged');
        """)
    for _ in range(2):
        database = Database(str(path), device_settings_only=device_only)
        try:
            assert database.fetchone("SELECT value FROM business_sentinel")["value"] == "unchanged"
            assert (
                database.fetchone("SELECT value FROM settings WHERE key='cloud.endpoint'")["value"]
                == "keep"
            )
            assert (
                database.fetchone("SELECT value FROM settings WHERE key='local_ai_model'") is None
            )
            assert (
                database.fetchone("SELECT name FROM sqlite_master WHERE name='translation_cache'")
                is None
            )
        finally:
            database.close()


def test_device_preferences_survive_reopen_without_backup_io(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setattr("costflow.services.cache.state_dir", lambda _: str(state))
    preferences = DevicePreferences(str(tmp_path))
    preferences.set_user_pref("hidden_columns", ["remark"])
    assert DevicePreferences(str(tmp_path)).get_user_pref("hidden_columns") == ["remark"]
    assert not (state / "auto_cache").exists()
    assert not (state / ".unclean").exists()
    assert not hasattr(preferences, "snapshot")
