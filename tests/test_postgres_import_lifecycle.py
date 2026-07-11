from __future__ import annotations

import asyncio
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest

from business_api.app import create_app
from business_api.config import Settings
from business_api.import_lifecycle import PostgresImportLifecycleStore


def _plain(value: Any) -> Any:
    return getattr(value, "obj", value)


class _FakeDatabase:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.keys: dict[tuple[str, str, str, str], str] = {}
        self.locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.queries: list[tuple[str, tuple[Any, ...]]] = []

    async def connect(self, _dsn: str):
        return _FakeConnection(self)


class _FakeConnection:
    def __init__(self, database: _FakeDatabase) -> None:
        self.database = database
        self.held_locks: list[asyncio.Lock] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, _exc_type, _exc, _traceback) -> None:
        for lock in reversed(self.held_locks):
            lock.release()

    def cursor(self):
        return _FakeCursor(self)


class _FakeCursor:
    def __init__(self, connection: _FakeConnection) -> None:
        self.connection = connection
        self.result: dict[str, Any] | None = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, _exc_type, _exc, _traceback) -> None:
        return None

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        normalized = " ".join(sql.split())
        self.connection.database.queries.append((normalized, params))
        if "lifecycle:insert_preview" in sql:
            self._insert_preview(params)
        elif "lifecycle:select_idempotency" in sql:
            key = tuple(str(value) for value in params)
            run_id = self.connection.database.keys.get(key)
            self.result = self._copy(run_id)
        elif "lifecycle:select_run_for_update" in sql:
            run_id = str(params[0])
            lock = self.connection.database.locks[run_id]
            await lock.acquire()
            self.connection.held_locks.append(lock)
            self.result = self._copy(run_id)
        elif "lifecycle:select_run" in sql:
            self.result = self._copy(str(params[0]))
        elif "lifecycle:mark_applying" in sql:
            self.result = self._transition(str(params[0]), "awaiting_confirmation", "applying")
        elif "lifecycle:mark_succeeded" in sql:
            result, run_id = dict(_plain(params[0])), str(params[1])
            row = self.connection.database.rows.get(run_id)
            if row is not None and row["status"] == "applying":
                row.update(status="succeeded", result=result, error=None)
                self.result = dict(row)
            else:
                self.result = None
        elif "lifecycle:mark_cancelled" in sql:
            run_id = str(params[0])
            row = self.connection.database.rows.get(run_id)
            if row is not None and row["status"] in {
                "uploaded",
                "validating",
                "awaiting_confirmation",
            }:
                row["status"] = "cancelled"
                self.result = dict(row)
            else:
                self.result = None
        elif "lifecycle:mark_failed" in sql:
            error, run_id = str(params[0]), str(params[1])
            row = self.connection.database.rows.get(run_id)
            if row is not None and row["status"] in {
                "uploaded",
                "validating",
                "awaiting_confirmation",
                "applying",
            }:
                row.update(status="failed", error=error)
                self.result = dict(row)
            else:
                self.result = None
        else:  # pragma: no cover - makes unexpected SQL immediately visible
            raise AssertionError(f"unexpected SQL: {normalized}")

    async def fetchone(self) -> dict[str, Any] | None:
        return dict(self.result) if self.result is not None else None

    def _insert_preview(self, params: tuple[Any, ...]) -> None:
        (
            run_id,
            org_id,
            user_id,
            actor_session_id,
            import_type,
            project_ids,
            idempotency_key,
            base_revision,
            file_hash,
            file_bytes,
            parser_version,
            preview_token_hash,
            preview_report,
            preview_metadata,
            upload_payload,
            parsed_state,
        ) = params
        key = (str(org_id), str(user_id), str(import_type), str(idempotency_key))
        if key in self.connection.database.keys:
            self.result = None
            return
        row = {
            "run_id": str(run_id),
            "org_id": str(org_id),
            "user_id": str(user_id),
            "actor_session_id": str(actor_session_id),
            "import_type": str(import_type),
            "project_ids": list(_plain(project_ids)),
            "idempotency_key": str(idempotency_key),
            "base_revision": int(base_revision),
            "file_hash": str(file_hash),
            "file_bytes": int(file_bytes),
            "parser_version": str(parser_version),
            "status": "awaiting_confirmation",
            "preview_token_hash": str(preview_token_hash),
            "preview_report": dict(_plain(preview_report)),
            "preview_metadata": dict(_plain(preview_metadata)),
            "upload_payload": bytes(upload_payload),
            "parsed_state": dict(_plain(parsed_state)),
            "result": None,
            "error": None,
        }
        self.connection.database.rows[str(run_id)] = row
        self.connection.database.keys[key] = str(run_id)
        self.result = dict(row)

    def _copy(self, run_id: str | None) -> dict[str, Any] | None:
        row = self.connection.database.rows.get(str(run_id)) if run_id else None
        return dict(row) if row is not None else None

    def _transition(
        self, run_id: str, expected: str, status: str
    ) -> dict[str, Any] | None:
        row = self.connection.database.rows.get(run_id)
        if row is None or row["status"] != expected:
            return None
        row["status"] = status
        return dict(row)


def _store(database: _FakeDatabase) -> PostgresImportLifecycleStore:
    return PostgresImportLifecycleStore("postgresql://fake", connect=database.connect)


async def _persist(
    store: PostgresImportLifecycleStore,
    *,
    key: str,
    token: str = "preview-token",
    file_hash: str = "a" * 64,
) -> dict[str, Any]:
    return await store.persist_preview(
        org_id="local",
        user_id="user-1",
        actor_session_id="session-1",
        import_type="project_master",
        project_ids=("project-1",),
        idempotency_key=key,
        base_revision=4,
        file_hash=file_hash,
        file_bytes=4,
        parser_version="parser-1",
        preview_token=token,
        preview_report={"rows": 1},
        preview_metadata={"filename": "projects.xlsx"},
        upload_payload=b"xlsx",
        parsed_state={"entity_type": "project_master", "rows": [{"project_id": "p1"}]},
    )


def test_postgres_store_persists_preview_and_replays_idempotently() -> None:
    async def scenario() -> None:
        database = _FakeDatabase()
        store = _store(database)
        first = await _persist(store, key="preview-1")
        duplicate = await _persist(store, key="preview-1")

        assert duplicate["run_id"] == first["run_id"]
        assert duplicate["preview_metadata"] == {"filename": "projects.xlsx"}
        assert duplicate["upload_payload"] == b"xlsx"
        assert duplicate["parsed_state"]["rows"] == [{"project_id": "p1"}]
        assert duplicate["preview_token_hash"] != "preview-token"
        with pytest.raises(RuntimeError, match="different preview input"):
            await _persist(store, key="preview-1", file_hash="b" * 64)

        all_sql = "\n".join(sql for sql, _params in database.queries)
        assert "projects.xlsx" not in all_sql
        assert "preview-token" not in all_sql
        assert "%s" in all_sql

    asyncio.run(scenario())


def test_postgres_store_locks_claim_and_persists_confirmation_result() -> None:
    async def scenario() -> None:
        database = _FakeDatabase()
        store = _store(database)
        preview = await _persist(store, key="confirm-1")

        claims = await asyncio.gather(
            store.claim_confirmation(
                run_id=preview["run_id"], token="preview-token", base_revision=4
            ),
            store.claim_confirmation(
                run_id=preview["run_id"], token="preview-token", base_revision=4
            ),
            return_exceptions=True,
        )
        assert sum(isinstance(item, dict) for item in claims) == 1
        assert sum(isinstance(item, RuntimeError) for item in claims) == 1
        assert any("for update" in sql.casefold() for sql, _params in database.queries)

        succeeded = await store.mark_succeeded(
            run_id=preview["run_id"], result={"ok": True, "revision": 5}
        )
        replay = await store.claim_confirmation(
            run_id=preview["run_id"], token="preview-token", base_revision=4
        )
        assert succeeded["status"] == "succeeded"
        assert replay["result"] == {"ok": True, "revision": 5}
        assert (await store.mark_succeeded(run_id=preview["run_id"], result={}))["result"] == {
            "ok": True,
            "revision": 5,
        }

    asyncio.run(scenario())


def test_postgres_store_persists_cancel_and_failure_terminal_states() -> None:
    async def scenario() -> None:
        database = _FakeDatabase()
        store = _store(database)
        cancelled = await _persist(store, key="cancel-1")
        failed = await _persist(store, key="failure-1", token="failure-token")

        assert (await store.cancel(cancelled["run_id"]))["status"] == "cancelled"
        assert (await store.cancel(cancelled["run_id"]))["status"] == "cancelled"
        with pytest.raises(RuntimeError, match="cancelled"):
            await store.claim_confirmation(
                run_id=cancelled["run_id"], token="preview-token", base_revision=4
            )

        await store.claim_confirmation(
            run_id=failed["run_id"], token="failure-token", base_revision=4
        )
        first_failure = await store.mark_failed(
            run_id=failed["run_id"], error="apply failed before commit"
        )
        replay = await store.mark_failed(run_id=failed["run_id"], error="replacement")
        assert first_failure["status"] == "failed"
        assert replay["error"] == "apply failed before commit"
        assert (await store.load(failed["run_id"]))["parsed_state"]["entity_type"] == (
            "project_master"
        )

    asyncio.run(scenario())


def test_production_app_composes_postgres_import_lifecycle_store() -> None:
    app = create_app(
        Settings(
            runtime_environment="production",
            business_db_dsn="postgresql://service@db/costflow",
            active_session_enforcement_enabled=True,
        )
    )

    assert isinstance(app.state.import_lifecycle_store, PostgresImportLifecycleStore)


def test_import_lifecycle_payload_migration_is_additive_and_role_scoped() -> None:
    sql = Path("business_api/sql/024_import_lifecycle_payload.sql").read_text(encoding="utf-8")

    assert "add column if not exists preview_metadata jsonb" in sql
    assert "add column if not exists upload_payload bytea" in sql
    assert "add column if not exists parsed_state jsonb" in sql
    assert "grant select, insert, update" in sql
    assert "to costflow_business" in sql
