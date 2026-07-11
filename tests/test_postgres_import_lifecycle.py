from __future__ import annotations

import asyncio
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from business_api.account_security import PostgresAccountSecurityStore
from business_api.app import create_app
from business_api.config import Settings
from business_api.file_imports import ParsedImportFile
from business_api.import_lifecycle import PostgresImportLifecycleStore
from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.sessions import PostgresSessionChecker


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
            run_id, org_id, user_id = (str(value) for value in params)
            lock = self.connection.database.locks[run_id]
            await lock.acquire()
            self.connection.held_locks.append(lock)
            self.result = self._copy_owned(run_id, org_id=org_id, user_id=user_id)
        elif "lifecycle:select_run" in sql:
            run_id, org_id, user_id = (str(value) for value in params)
            self.result = self._copy_owned(run_id, org_id=org_id, user_id=user_id)
        elif "lifecycle:mark_applying" in sql:
            run_id, org_id, user_id = (str(value) for value in params)
            self.result = self._transition(
                run_id,
                "awaiting_confirmation",
                "applying",
                org_id=org_id,
                user_id=user_id,
            )
        elif "lifecycle:mark_succeeded" in sql:
            result = dict(_plain(params[0]))
            run_id, org_id, user_id = (str(value) for value in params[1:])
            row = self._owned_row(run_id, org_id=org_id, user_id=user_id)
            if row is not None and row["status"] == "applying":
                row.update(status="succeeded", result=result, error=None)
                self.result = dict(row)
            else:
                self.result = None
        elif "lifecycle:mark_cancelled" in sql:
            run_id, org_id, user_id = (str(value) for value in params)
            row = self._owned_row(run_id, org_id=org_id, user_id=user_id)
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
            error = str(params[0])
            run_id, org_id, user_id = (str(value) for value in params[1:])
            row = self._owned_row(run_id, org_id=org_id, user_id=user_id)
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

    def _owned_row(
        self, run_id: str, *, org_id: str, user_id: str
    ) -> dict[str, Any] | None:
        row = self.connection.database.rows.get(run_id)
        if row is None or row["org_id"] != org_id or row["user_id"] != user_id:
            return None
        return row

    def _copy_owned(
        self, run_id: str, *, org_id: str, user_id: str
    ) -> dict[str, Any] | None:
        row = self._owned_row(run_id, org_id=org_id, user_id=user_id)
        return dict(row) if row is not None else None

    def _transition(
        self,
        run_id: str,
        expected: str,
        status: str,
        *,
        org_id: str,
        user_id: str,
    ) -> dict[str, Any] | None:
        row = self._owned_row(run_id, org_id=org_id, user_id=user_id)
        if row is None or row["status"] != expected:
            return None
        row["status"] = status
        return dict(row)


def _store(database: _FakeDatabase) -> PostgresImportLifecycleStore:
    return PostgresImportLifecycleStore("postgresql://fake", connect=database.connect)


class _ProductionAuth:
    async def user_from_bearer(self, token: str) -> UserContext:
        return UserContext(user_id=token, role="super_admin", project_ids=["project-1"])


class _TestPostgresSessionChecker(PostgresSessionChecker):
    async def require_active(self, *, user: UserContext, session_id: str) -> None:
        if not session_id:
            raise RuntimeError("session required")

    async def end_session(self, *, user: UserContext, session_id: str) -> None:
        return None


class _TestPostgresAccountSecurity(PostgresAccountSecurityStore):
    async def requires_password_change(self, *, user_id: str, token_flag: bool) -> bool:
        del user_id
        return token_flag


class _TestPostgresRepository(PostgresBusinessRepository):
    async def source_revision(self, *, source_kind: str, source_key: str) -> int:
        del source_kind, source_key
        return 0


def _production_app(
    database: _FakeDatabase,
    apply,
):
    return create_app(
        Settings(
            runtime_environment="production",
            business_db_dsn="postgresql://service@db/costflow",
            active_session_enforcement_enabled=True,
        ),
        auth_backend=_ProductionAuth(),
        repository=_TestPostgresRepository("postgresql://fake"),
        session_checker=_TestPostgresSessionChecker("postgresql://fake"),
        account_security=_TestPostgresAccountSecurity(
            dsn="postgresql://fake",
            failure_limit=5,
            lockout_seconds=60,
            escalation_seconds=120,
            escalation_after_locks=2,
            window_seconds=60,
        ),
        import_lifecycle_store=_store(database),
        secure_import_apply=apply,
    )


def _entry_headers(*, user_id: str = "user-1", key: str = "restart-1") -> dict[str, str]:
    return {
        "Authorization": f"Bearer {user_id}",
        "X-CostFlow-Client-Version": "2.2.0",
        "X-CostFlow-Actor-Session-Id": "session-1",
        "X-CostFlow-Org-Id": "local",
        "X-CostFlow-Import-Type": "project_master",
        "X-CostFlow-Filename": "projects.xlsx",
        "X-CostFlow-Project-Ids": "project-1",
        "X-CostFlow-Base-Revision": "0",
        "Idempotency-Key": key,
    }


def _patch_preview(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "business_api.secure_file_imports.parse_import_path",
        lambda **_kwargs: ParsedImportFile(
            import_type="project_master",
            entity_type="project_master",
            rows=[{"project_id": "project-1", "project_name": "Alpha"}],
        ),
    )
    monkeypatch.setattr(
        "business_api.secure_file_imports.inspect_archive",
        lambda _payload: {"sha256": "f" * 64, "rows": 1},
    )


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
                run_id=preview["run_id"],
                org_id="local",
                user_id="user-1",
                token="preview-token",
                base_revision=4,
            ),
            store.claim_confirmation(
                run_id=preview["run_id"],
                org_id="local",
                user_id="user-1",
                token="preview-token",
                base_revision=4,
            ),
            return_exceptions=True,
        )
        assert sum(isinstance(item, dict) for item in claims) == 1
        assert sum(isinstance(item, RuntimeError) for item in claims) == 1
        assert any("for update" in sql.casefold() for sql, _params in database.queries)

        succeeded = await store.mark_succeeded(
            run_id=preview["run_id"],
            org_id="local",
            user_id="user-1",
            result={"ok": True, "revision": 5},
        )
        replay = await store.claim_confirmation(
            run_id=preview["run_id"],
            org_id="local",
            user_id="user-1",
            token="preview-token",
            base_revision=4,
        )
        assert succeeded["status"] == "succeeded"
        assert replay["result"] == {"ok": True, "revision": 5}
        assert (
            await store.mark_succeeded(
                run_id=preview["run_id"], org_id="local", user_id="user-1", result={}
            )
        )["result"] == {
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

        assert (
            await store.cancel(cancelled["run_id"], org_id="local", user_id="user-1")
        )["status"] == "cancelled"
        assert (
            await store.cancel(cancelled["run_id"], org_id="local", user_id="user-1")
        )["status"] == "cancelled"
        with pytest.raises(RuntimeError, match="cancelled"):
            await store.claim_confirmation(
                run_id=cancelled["run_id"],
                org_id="local",
                user_id="user-1",
                token="preview-token",
                base_revision=4,
            )

        await store.claim_confirmation(
            run_id=failed["run_id"],
            org_id="local",
            user_id="user-1",
            token="failure-token",
            base_revision=4,
        )
        first_failure = await store.mark_failed(
            run_id=failed["run_id"],
            org_id="local",
            user_id="user-1",
            error="apply failed before commit",
        )
        replay = await store.mark_failed(
            run_id=failed["run_id"],
            org_id="local",
            user_id="user-1",
            error="replacement",
        )
        assert first_failure["status"] == "failed"
        assert replay["error"] == "apply failed before commit"
        assert (
            await store.load(failed["run_id"], org_id="local", user_id="user-1")
        )["parsed_state"]["entity_type"] == (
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


def test_production_app_restart_confirms_durable_preview_exactly_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_preview(monkeypatch)
    database = _FakeDatabase()
    writes: list[tuple[str, str]] = []

    async def apply(parsed, run, idempotency_key: str):
        writes.append((parsed.rows[0]["project_name"], run.user_id))
        return {"ok": True, "idempotency_key": idempotency_key, "revision": 1}

    first_app = _production_app(database, apply)
    preview = TestClient(first_app).post(
        "/imports/files",
        headers=_entry_headers(),
        content=b"durable-xlsx",
    )
    assert preview.status_code == 200
    preview_body = preview.json()
    assert preview_body["status"] == "awaiting_confirmation"
    assert first_app.state.secure_import_service._pending == {}
    stored_preview = database.rows[preview_body["run_id"]]
    assert stored_preview["upload_payload"] == b"durable-xlsx"
    assert stored_preview["parsed_state"]["rows"][0]["project_name"] == "Alpha"

    restarted_app = _production_app(database, apply)
    confirm_body = {
        "preview_token": preview_body["preview_token"],
        "base_revision": 0,
    }
    denied = TestClient(restarted_app).post(
        f"/imports/files/{preview_body['run_id']}/confirm",
        headers=_entry_headers(user_id="user-2"),
        json=confirm_body,
    )
    first_confirm = TestClient(restarted_app).post(
        f"/imports/files/{preview_body['run_id']}/confirm",
        headers=_entry_headers(),
        json=confirm_body,
    )
    replay = TestClient(restarted_app).post(
        f"/imports/files/{preview_body['run_id']}/confirm",
        headers=_entry_headers(),
        json=confirm_body,
    )

    assert denied.status_code == 404
    assert first_confirm.status_code == 200
    assert replay.status_code == 200
    assert replay.json() == first_confirm.json()
    assert writes == [("Alpha", "user-1")]


def test_production_app_restart_cancel_is_owned_and_idempotent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_preview(monkeypatch)
    database = _FakeDatabase()

    async def apply(_parsed, _run, _idempotency_key: str):
        raise AssertionError("cancelled import must not apply")

    preview = TestClient(_production_app(database, apply)).post(
        "/imports/files",
        headers=_entry_headers(key="cancel-restart"),
        content=b"cancel-xlsx",
    ).json()
    restarted = TestClient(_production_app(database, apply))
    path = f"/imports/files/{preview['run_id']}/cancel"

    denied = restarted.post(path, headers=_entry_headers(user_id="user-2"))
    first = restarted.post(path, headers=_entry_headers())
    replay = restarted.post(path, headers=_entry_headers())
    confirm = restarted.post(
        f"/imports/files/{preview['run_id']}/confirm",
        headers=_entry_headers(),
        json={"preview_token": preview["preview_token"], "base_revision": 0},
    )

    assert denied.status_code == 404
    assert first.status_code == 200 and first.json()["status"] == "cancelled"
    assert replay.json() == first.json()
    assert confirm.status_code == 409


def test_production_app_restart_persists_apply_failure_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_preview(monkeypatch)
    database = _FakeDatabase()
    attempts: list[str] = []

    async def fail(_parsed, _run, idempotency_key: str):
        attempts.append(idempotency_key)
        raise RuntimeError("apply failed after restart")

    preview = TestClient(_production_app(database, fail)).post(
        "/imports/files",
        headers=_entry_headers(key="failure-restart"),
        content=b"failure-xlsx",
    ).json()
    restarted = TestClient(_production_app(database, fail))
    path = f"/imports/files/{preview['run_id']}/confirm"
    body = {"preview_token": preview["preview_token"], "base_revision": 0}

    first = restarted.post(path, headers=_entry_headers(), json=body)
    replay = restarted.post(path, headers=_entry_headers(), json=body)
    stored = asyncio.run(
        _store(database).load(
            preview["run_id"],
            org_id="local",
            user_id="user-1",
        )
    )

    assert first.status_code == 409
    assert replay.status_code == 409
    assert attempts == ["failure-restart"]
    assert stored["status"] == "failed"
    assert stored["error"] == "apply failed after restart"


def test_development_app_keeps_explicit_in_memory_lifecycle() -> None:
    app = create_app(Settings(runtime_environment="development"), auth_backend=_ProductionAuth())

    assert app.state.import_lifecycle_store is None
    assert app.state.secure_import_service._durable_lifecycle is None
