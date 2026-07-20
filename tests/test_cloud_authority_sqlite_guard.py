from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from costflow.db import (
    CloudAuthorityLocalReadError,
    CloudAuthorityLocalWriteError,
    Database,
    SettingsDAO,
)


def test_device_settings_only_database_skips_every_business_migration(
    tmp_path: Path,
    monkeypatch,
) -> None:
    def reject_business_migration(_database) -> None:
        raise AssertionError("device-settings bootstrap ran business migrations")

    monkeypatch.setattr(Database, "_migrate", reject_business_migration)
    database = Database(
        str(tmp_path / "guard.db"),
        device_settings_only=True,
    )
    try:
        tables = {
            str(row["name"])
            for row in database.fetchall(
                "select name from sqlite_master where type='table'"
            )
        }
        assert tables == {"settings"}
        SettingsDAO(database).set("ui_language", "en")
        assert SettingsDAO(database).get("ui_language") == "en"
    finally:
        database.close()


def test_cloud_authority_guard_blocks_shared_and_future_table_writes(tmp_path: Path) -> None:
    database = Database(str(tmp_path / "guard.db"))
    try:
        database.execute(
            "insert into cloud_project_master(org_id,project_id,project_name) values(?,?,?)",
            ("local", "p1", "Before Guard"),
        )
        database.execute("create table future_shared_business(id text primary key, value text)")
        assert (
            database.fetchone(
                "select project_name from cloud_project_master where project_id=?", ("p1",)
            )["project_name"]
            == "Before Guard"
        )

        database.enable_cloud_authority_write_guard()

        with pytest.raises(CloudAuthorityLocalWriteError, match="cloud_project_master"):
            database.execute(
                "update cloud_project_master set project_name=? where project_id=?",
                ("Forbidden", "p1"),
            )
        with pytest.raises(CloudAuthorityLocalWriteError, match="future_shared_business"):
            database.execute(
                "insert into future_shared_business(id,value) values(?,?)",
                ("x", "Forbidden"),
            )
    finally:
        database.close()


def test_cloud_authority_guard_allows_only_explicit_device_state_tables(tmp_path: Path) -> None:
    database = Database(str(tmp_path / "guard.db"))
    try:
        database.enable_cloud_authority_write_guard()

        SettingsDAO(database).set("window.scale", "125")

        assert SettingsDAO(database).get("window.scale") == "125"
        with pytest.raises(CloudAuthorityLocalReadError, match="settings"):
            database.fetchone(
                "select value from settings where key=?",
                ("window.scale",),
            )
        with pytest.raises(CloudAuthorityLocalWriteError, match="sync_queue"):
            database.execute(
                "insert into sync_queue(table_name,record_key,action,payload,updated_at) "
                "values(?,?,?,?,?)",
                ("cloud_project_master", "p1", "upsert", "{}", 1.0),
            )
        with pytest.raises(CloudAuthorityLocalWriteError, match="sync_runtime"):
            database.set_outbox_enabled(True)
        with pytest.raises(CloudAuthorityLocalWriteError, match="sync_runtime"):
            with database.suppress_outbox():
                pass
    finally:
        database.close()


def test_cloud_authority_guard_blocks_shared_business_reads_and_counts_denials(
    tmp_path: Path,
) -> None:
    database = Database(str(tmp_path / "guard.db"))
    try:
        database.execute(
            "insert into cloud_project_master(org_id,project_id,project_name) values(?,?,?)",
            ("local", "p1", "Before Guard"),
        )
        database.enable_cloud_authority_write_guard()

        with pytest.raises(CloudAuthorityLocalReadError, match="cloud_project_master"):
            database.fetchone(
                "select project_name from cloud_project_master where project_id=?",
                ("p1",),
            )
        with pytest.raises(CloudAuthorityLocalReadError, match="sync_queue"):
            database.fetchone_ro("select count(*) as n from sync_queue")

        counters = database.cloud_authority_runtime_counters()
        assert counters["shared_business_reads"] == 2
        assert counters["shared_business_writes"] == 0
        assert counters["sync_queue_accesses"] == 1
    finally:
        database.close()


def test_cloud_authority_settings_are_key_allowlisted_and_business_values_stay_unreadable(
    tmp_path: Path,
) -> None:
    database = Database(str(tmp_path / "guard.db"))
    try:
        settings = SettingsDAO(database)
        settings.set("ui_language", "zh")
        settings.set("update.last_manifest_ts", "123")
        settings.set("analysis_overrides", '{"shared":"business"}')
        settings.set("cloud.business_api_allow_local_fallback", "1")
        database.enable_cloud_authority_write_guard()

        assert settings.get("ui_language") == "zh"
        settings.set("ui_language", "en")
        assert settings.get("ui_language") == "en"
        assert settings.get("update.last_manifest_ts") == "123"

        with pytest.raises(CloudAuthorityLocalReadError, match="analysis_overrides"):
            settings.get("analysis_overrides")
        with pytest.raises(
            CloudAuthorityLocalReadError,
            match="cloud.business_api_allow_local_fallback",
        ):
            settings.get("cloud.business_api_allow_local_fallback")
        with pytest.raises(CloudAuthorityLocalWriteError, match="analysis_overrides"):
            settings.set("analysis_overrides", "{}")
        with pytest.raises(
            CloudAuthorityLocalWriteError,
            match="cloud.business_api_allow_local_fallback",
        ):
            settings.set("cloud.business_api_allow_local_fallback", "0")
        with pytest.raises(CloudAuthorityLocalWriteError, match="analysis_overrides"):
            with database.transaction() as connection:
                connection.execute(
                    "insert or replace into settings(key,value) values(?,?)",
                    ("analysis_overrides", "{}"),
                )

        counters = database.cloud_authority_runtime_counters()
        assert counters["forbidden_setting_reads"] == 2
        assert counters["forbidden_setting_writes"] == 3
        assert counters["local_fallback_attempts"] == 2
    finally:
        database.close()


@pytest.mark.parametrize("table", ["translation_cache", "downloads_index"])
def test_cloud_authority_guard_does_not_allowlist_business_derived_local_caches(
    tmp_path: Path,
    table: str,
) -> None:
    database = Database(str(tmp_path / "guard.db"))
    try:
        database.enable_cloud_authority_write_guard()

        with pytest.raises(CloudAuthorityLocalReadError, match=table):
            database.fetchone(f"select count(*) as n from {table}")
        with pytest.raises(CloudAuthorityLocalWriteError, match=table):
            if table == "translation_cache":
                database.execute(
                    "insert into translation_cache"
                    "(src_hash,src_text,dst_text,provider,updated_at) values(?,?,?,?,?)",
                    ("h", "business source", "translated", "test", 1),
                )
            else:
                database.execute(
                    "insert into downloads_index"
                    "(record_id,link_hash,file_path,downloaded_at) values(?,?,?,?)",
                    (1, "h", "C:\\download.txt", 1),
                )
    finally:
        database.close()


def test_cloud_authority_translation_remains_transient_without_sqlite_cache(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from costflow.services import translate

    database = Database(str(tmp_path / "guard.db"))
    try:
        database.enable_cloud_authority_write_guard()
        monkeypatch.setattr(
            translate,
            "_PROVIDERS",
            [("stub", lambda *_args, **_kwargs: "translated")],
        )

        result = translate.translate_text("shared business text", database)

        assert result.text == "translated"
        assert result.cached is False
        counters = database.cloud_authority_runtime_counters()
        assert counters["shared_business_reads"] == 0
        assert counters["shared_business_writes"] == 0
    finally:
        database.close()


def test_shipping_spec_excludes_legacy_local_authority_modules() -> None:
    spec = Path(__file__).resolve().parents[1].joinpath("CostFlow.spec").read_text(
        encoding="utf-8"
    )

    for module in (
        "costflow.recovery",
        "costflow.services.local_rescue_service",
        "costflow.services.sync_driver",
        "costflow.services.sync_engine",
        "costflow.services.reconcile",
        "costflow.views.conflict_inbox_dialog",
        "costflow.views.dead_queue_dialog",
        "costflow.views.local_rescue_dialog",
        "costflow.views.reconcile_dialog",
    ):
        assert f'"{module}"' in spec
    assert "filter=_include_shipping_submodule" in spec


def test_cloud_authority_guard_forces_online_reads_and_disables_env_fallback(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from costflow.services import business_api_read_models as read_models

    database = Database(str(tmp_path / "guard.db"))
    try:
        monkeypatch.setenv(read_models.ENV_BUSINESS_API_READ_MODELS, "0")
        monkeypatch.setenv(read_models.ENV_BUSINESS_API_ALLOW_LOCAL_FALLBACK, "1")
        database.enable_cloud_authority_write_guard()

        assert read_models.business_api_read_models_enabled(database) is True
        assert read_models.business_api_local_fallback_allowed(database) is False
        assert database.cloud_authority_runtime_counters()["local_fallback_attempts"] == 0
    finally:
        database.close()


def test_cloud_authority_guard_covers_raw_transaction_connection(tmp_path: Path) -> None:
    database = Database(str(tmp_path / "guard.db"))
    try:
        database.enable_cloud_authority_write_guard()

        with pytest.raises(CloudAuthorityLocalWriteError, match="cloud_vendor_master"):
            with database.transaction() as connection:
                connection.execute(
                    "insert into cloud_vendor_master(org_id,vendor_id,vendor_name) values(?,?,?)",
                    ("local", "v1", "Forbidden"),
                )

        with pytest.raises(CloudAuthorityLocalReadError, match="cloud_vendor_master"):
            database.fetchone("select count(*) as n from cloud_vendor_master")
    finally:
        database.close()


def test_cloud_authority_guard_cannot_be_weakened_after_activation(tmp_path: Path) -> None:
    database = Database(str(tmp_path / "guard.db"))
    try:
        database.enable_cloud_authority_write_guard()

        with pytest.raises(RuntimeError, match="already active"):
            database.enable_cloud_authority_write_guard(
                local_write_tables={"settings", "sync_queue"}
            )
        with pytest.raises(sqlite3.DatabaseError):
            database._conn.execute("pragma writable_schema=on")  # noqa: SLF001
    finally:
        database.close()
