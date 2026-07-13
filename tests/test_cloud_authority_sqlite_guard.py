from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from costflow.db import CloudAuthorityLocalWriteError, Database


def test_cloud_authority_guard_blocks_shared_and_future_table_writes(tmp_path: Path) -> None:
    database = Database(str(tmp_path / "guard.db"))
    try:
        database.execute(
            "insert into cloud_project_master(org_id,project_id,project_name) values(?,?,?)",
            ("local", "p1", "Before Guard"),
        )
        database.execute("create table future_shared_business(id text primary key, value text)")

        database.enable_cloud_authority_write_guard()

        assert (
            database.fetchone(
                "select project_name from cloud_project_master where project_id=?", ("p1",)
            )["project_name"]
            == "Before Guard"
        )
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

        database.execute(
            "insert into settings(key,value) values(?,?) "
            "on conflict(key) do update set value=excluded.value",
            ("window.scale", "125"),
        )

        assert (
            database.fetchone("select value from settings where key=?", ("window.scale",))["value"]
            == "125"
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

        assert database.fetchone("select count(*) as n from cloud_vendor_master")["n"] == 0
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
