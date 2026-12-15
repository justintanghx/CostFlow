from __future__ import annotations

import asyncio
import weakref
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from business_api.account_security import PostgresAccountSecurityStore
from business_api.app import create_app
from business_api.config import Settings
from business_api.file_imports import ParsedImportFile
from business_api.import_lifecycle import (
    DEFAULT_IMPORT_APPLY_LEASE_SECONDS,
    PostgresImportLifecycleStore,
)
from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.secure_file_imports import SecureImportService, _parsed_fingerprint
from business_api.sessions import PostgresSessionChecker


def _plain(value: Any) -> Any:
    return getattr(value, "obj", value)


class _FakeDatabase:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.keys: dict[tuple[str, str, str, str], str] = {}
        self.locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.queries: list[tuple[str, tuple[Any, ...]]] = []
        self.now = datetime(2026, 7, 11, tzinfo=UTC)

    def advance(self, *, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)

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
        if "lifecycle:validation_guard" in sql:
            lock = self.connection.database.locks[str(params[0])]
            acquired = not lock.locked()
            if acquired:
                await lock.acquire()
                self.connection.held_locks.append(lock)
            self.result = {"acquired": acquired}
        elif "lifecycle:retain_validation_input" in sql:
            payload, run_id, org_id, user_id, digest, size, _same_payload = params
            row = self._owned_row(str(run_id), org_id=str(org_id), user_id=str(user_id))
            if (row is not None and row["status"] == "validating"
                    and row["file_hash"] == digest and row["file_bytes"] == size
                    and (not row["upload_payload"] or row["upload_payload"] == payload)):
                row["upload_payload"] = bytes(payload)
                self.result = dict(row)
            else:
                self.result = None
        elif "lifecycle:insert_preview" in sql:
            self._insert_preview(params)
        elif "lifecycle:reserve_preview" in sql:
            self._reserve_preview(params)
        elif "lifecycle:complete_reserved_preview" in sql:
            (
                token_hash,
                parser_version,
                preview_report,
                preview_metadata,
                upload_payload,
                parsed_state,
                run_id,
                org_id,
                user_id,
            ) = params
            row = self._owned_row(str(run_id), org_id=str(org_id), user_id=str(user_id))
            if row is not None and row["status"] == "validating":
                row.update(
                    status="awaiting_confirmation",
                    preview_token_hash=str(token_hash),
                    parser_version=str(parser_version),
                    preview_report=dict(_plain(preview_report)),
                    preview_metadata=dict(_plain(preview_metadata)),
                    upload_payload=bytes(upload_payload),
                    parsed_state=dict(_plain(parsed_state)),
                )
                self.result = dict(row)
            else:
                self.result = None
        elif "lifecycle:fail_reserved_preview" in sql:
            error, run_id, org_id, user_id = params
            row = self._owned_row(str(run_id), org_id=str(org_id), user_id=str(user_id))
            if row is not None and row["status"] == "validating":
                row.update(status="failed", error=str(error))
                self.result = dict(row)
            else:
                self.result = None
        elif "lifecycle:resume_idempotency" in sql:
            token_hash, org_id, user_id, import_type, key = params
            run_id = self.connection.database.keys.get(
                (str(org_id), str(user_id), str(import_type), str(key))
            )
            row = self.connection.database.rows.get(str(run_id)) if run_id else None
            if row is not None and row["status"] == "awaiting_confirmation":
                row["preview_token_hash"] = str(token_hash)
                self.result = dict(row)
            else:
                self.result = None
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
            claim_id, lease_seconds = str(params[0]), int(params[1])
            run_id, org_id, user_id = (str(value) for value in params[2:])
            row = self._owned_row(run_id, org_id=org_id, user_id=user_id)
            lease_expired = row is not None and (
                row["apply_lease_until"] is None
                or row["apply_lease_until"] <= self.connection.database.now
            )
            if row is not None and (
                row["status"] == "awaiting_confirmation"
                or (row["status"] == "applying" and lease_expired)
            ):
                row.update(
                    status="applying",
                    apply_claim_id=claim_id,
                    apply_lease_until=(
                        self.connection.database.now + timedelta(seconds=lease_seconds)
                    ),
                    apply_attempt_count=row["apply_attempt_count"] + 1,
                )
                self.result = dict(row)
            else:
                self.result = None
        elif "lifecycle:replace_preview" in sql:
            token_hash = str(params[0])
            preview_report = dict(_plain(params[1]))
            preview_metadata = dict(_plain(params[2]))
            run_id, org_id, user_id = (str(value) for value in params[3:])
            row = self._owned_row(
                run_id,
                org_id=org_id,
                user_id=user_id,
            )
            if row is not None and row["status"] == "awaiting_confirmation":
                row.update(
                    preview_token_hash=token_hash,
                    preview_report=preview_report,
                    preview_metadata=preview_metadata,
                )
                self.result = dict(row)
            else:
                self.result = None
        elif "lifecycle:renew_apply_lease" in sql:
            lease_seconds = int(params[0])
            run_id, org_id, user_id, claim_id = (str(value) for value in params[1:])
            row = self._owned_row(run_id, org_id=org_id, user_id=user_id)
            if (
                row is not None
                and row["status"] == "applying"
                and row["apply_claim_id"] == claim_id
            ):
                row["apply_lease_until"] = self.connection.database.now + timedelta(
                    seconds=lease_seconds
                )
                self.result = dict(row)
            else:
                self.result = None
        elif "lifecycle:mark_succeeded" in sql:
            result = dict(_plain(params[0]))
            run_id, org_id, user_id, claim_id = (str(value) for value in params[1:])
            row = self._owned_row(run_id, org_id=org_id, user_id=user_id)
            if (
                row is not None
                and row["status"] == "applying"
                and row["apply_claim_id"] == claim_id
            ):
                row.update(
                    status="succeeded",
                    result=result,
                    error=None,
                    apply_lease_until=None,
                )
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
            run_id, org_id, user_id, claim_id = (str(value) for value in params[1:])
            row = self._owned_row(run_id, org_id=org_id, user_id=user_id)
            if (
                row is not None
                and row["status"] == "applying"
                and row["apply_claim_id"] == claim_id
            ):
                row.update(status="failed", error=error, apply_lease_until=None)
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
            "apply_claim_id": None,
            "apply_lease_until": None,
            "apply_attempt_count": 0,
        }
        self.connection.database.rows[str(run_id)] = row
        self.connection.database.keys[key] = str(run_id)
        self.result = dict(row)

    def _reserve_preview(self, params: tuple[Any, ...]) -> None:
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
            preview_metadata,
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
            "status": "validating",
            "preview_token_hash": "",
            "preview_report": {},
            "preview_metadata": dict(_plain(preview_metadata)),
            "upload_payload": b"",
            "parsed_state": {},
            "result": None,
            "error": None,
            "apply_claim_id": None,
            "apply_lease_until": None,
            "apply_attempt_count": 0,
        }
        self.connection.database.rows[str(run_id)] = row
        self.connection.database.keys[key] = str(run_id)
        self.result = dict(row)

    def _copy(self, run_id: str | None) -> dict[str, Any] | None:
        row = self.connection.database.rows.get(str(run_id)) if run_id else None
        return dict(row) if row is not None else None

    def _owned_row(self, run_id: str, *, org_id: str, user_id: str) -> dict[str, Any] | None:
        row = self.connection.database.rows.get(run_id)
        if row is None or row["org_id"] != org_id or row["user_id"] != user_id:
            return None
        return row

    def _copy_owned(self, run_id: str, *, org_id: str, user_id: str) -> dict[str, Any] | None:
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


def _store(database: _FakeDatabase, *, lease_seconds: int = 30) -> PostgresImportLifecycleStore:
    return PostgresImportLifecycleStore(
        "postgresql://fake",
        connect=database.connect,
        lease_seconds=lease_seconds,
    )


def test_import_apply_lease_default_matches_long_operation_budget() -> None:
    store = PostgresImportLifecycleStore("postgresql://example.invalid/example")

    assert store.lease_seconds == DEFAULT_IMPORT_APPLY_LEASE_SECONDS == 300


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


class _CrashOnSuccessStore(PostgresImportLifecycleStore):
    def __init__(self, database: _FakeDatabase) -> None:
        super().__init__(
            "postgresql://fake",
            connect=database.connect,
            lease_seconds=30,
        )
        self._crash_once = True

    async def mark_succeeded(self, **kwargs):
        if self._crash_once:
            self._crash_once = False
            raise RuntimeError("simulated process death after domain apply")
        return await super().mark_succeeded(**kwargs)


class _CrashOnFailureStore(PostgresImportLifecycleStore):
    def __init__(self, database: _FakeDatabase) -> None:
        super().__init__(
            "postgresql://fake",
            connect=database.connect,
            lease_seconds=30,
        )

    async def mark_failed(self, **_kwargs):
        raise RuntimeError("simulated process death while recording apply failure")


def _production_app(
    database: _FakeDatabase,
    apply,
    *,
    lifecycle_store: PostgresImportLifecycleStore | None = None,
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
        import_lifecycle_store=lifecycle_store or _store(database),
        secure_import_apply=apply,
    )


def _entry_headers(*, user_id: str = "user-1", key: str = "restart-1") -> dict[str, str]:
    return {
        "Authorization": f"Bearer {user_id}",
        "X-CostFlow-Client-Version": "2.2.1",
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
        claim = next(item for item in claims if isinstance(item, dict))
        assert claim["apply_claim_id"]
        assert claim["apply_attempt_count"] == 1

        succeeded = await store.mark_succeeded(
            run_id=preview["run_id"],
            org_id="local",
            user_id="user-1",
            claim_id=claim["apply_claim_id"],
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
                run_id=preview["run_id"],
                org_id="local",
                user_id="user-1",
                claim_id=claim["apply_claim_id"],
                result={},
            )
        )["result"] == {
            "ok": True,
            "revision": 5,
        }

    asyncio.run(scenario())


def test_postgres_store_replaces_preview_and_invalidates_old_token() -> None:
    async def scenario() -> None:
        database = _FakeDatabase()
        store = _store(database)
        preview = await _persist(store, key="resolve-preview")

        replaced = await store.replace_preview(
            run_id=preview["run_id"],
            org_id="local",
            user_id="user-1",
            token="preview-token",
            base_revision=4,
            replacement_token="resolved-token",
            preview_report={
                "rows": 1,
                "identity_reconciliation": {
                    "confirm_allowed": True,
                    "reconciliation_plan_hash": "a" * 64,
                },
            },
            preview_metadata={
                "filename": "projects.xlsx",
                "ramp_resolutions": [{"ambiguity_id": "b" * 64}],
            },
        )

        assert replaced["status"] == "awaiting_confirmation"
        assert replaced["preview_report"]["identity_reconciliation"]["confirm_allowed"] is True
        assert replaced["preview_metadata"]["ramp_resolutions"] == [{"ambiguity_id": "b" * 64}]
        with pytest.raises(
            RuntimeError,
            match="preview confirmation token is invalid",
        ):
            await store.claim_confirmation(
                run_id=preview["run_id"],
                org_id="local",
                user_id="user-1",
                token="preview-token",
                base_revision=4,
            )
        claim = await store.claim_confirmation(
            run_id=preview["run_id"],
            org_id="local",
            user_id="user-1",
            token="resolved-token",
            base_revision=4,
        )
        assert claim["status"] == "applying"

    asyncio.run(scenario())


def test_postgres_store_persists_cancel_and_failure_terminal_states() -> None:
    async def scenario() -> None:
        database = _FakeDatabase()
        store = _store(database)
        cancelled = await _persist(store, key="cancel-1")
        failed = await _persist(store, key="failure-1", token="failure-token")

        assert (await store.cancel(cancelled["run_id"], org_id="local", user_id="user-1"))[
            "status"
        ] == "cancelled"
        assert (await store.cancel(cancelled["run_id"], org_id="local", user_id="user-1"))[
            "status"
        ] == "cancelled"
        with pytest.raises(RuntimeError, match="cancelled"):
            await store.claim_confirmation(
                run_id=cancelled["run_id"],
                org_id="local",
                user_id="user-1",
                token="preview-token",
                base_revision=4,
            )

        claim = await store.claim_confirmation(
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
            claim_id=claim["apply_claim_id"],
            error="apply failed before commit",
        )
        replay = await store.mark_failed(
            run_id=failed["run_id"],
            org_id="local",
            user_id="user-1",
            claim_id=claim["apply_claim_id"],
            error="replacement",
        )
        assert first_failure["status"] == "failed"
        assert replay["error"] == "apply failed before commit"
        assert (await store.load(failed["run_id"], org_id="local", user_id="user-1"))[
            "parsed_state"
        ]["entity_type"] == ("project_master")

    asyncio.run(scenario())


@pytest.mark.parametrize("method", ["mark_failed", "mark_succeeded"])
def test_terminal_update_releases_locked_row_after_checks(monkeypatch, method):
    refs = []
    updates = []
    original_locked = PostgresImportLifecycleStore._locked_run
    original_execute = _FakeCursor.execute

    class TrackedRow(dict):
        pass

    async def locked(self, *args, **kwargs):
        row = TrackedRow(await original_locked(self, *args, **kwargs))
        refs.append(weakref.ref(row))
        return row

    async def execute(self, sql, params=()):
        if f"lifecycle:{method}" in sql:
            assert refs[-1]() is None
            assert "returning" in sql and "parsed_state" in sql and "upload_payload" in sql
            updates.append(method)
        return await original_execute(self, sql, params)

    monkeypatch.setattr(PostgresImportLifecycleStore, "_locked_run", locked)
    monkeypatch.setattr(_FakeCursor, "execute", execute)

    async def scenario():
        store = _store(_FakeDatabase())
        preview = await _persist(store, key=method)
        owner = {"run_id": preview["run_id"], "org_id": "local", "user_id": "user-1"}
        payload = {"error": "original failure"} if method == "mark_failed" else {"result": {"ok": True}}
        terminal = getattr(store, method)
        with pytest.raises(RuntimeError, match="only a claimed import"):
            await terminal(**owner, claim_id="not-claimed", **payload)
        assert not updates
        claimed = await store.claim_confirmation(**owner, token="preview-token", base_revision=4)
        with pytest.raises(RuntimeError, match="no longer authoritative"):
            await terminal(**owner, claim_id="wrong-claim", **payload)
        assert not updates
        result = await terminal(**owner, claim_id=claimed["apply_claim_id"], **payload)
        assert result["status"] == method.removeprefix("mark_")
        assert result["upload_payload"] == preview["upload_payload"]
        assert result["parsed_state"] == preview["parsed_state"]
        assert result["apply_lease_until"] is None
        replay_payload = {"error": "replacement"} if method == "mark_failed" else {"result": {}}
        replay = await terminal(**owner, claim_id="ignored-after-terminal", **replay_payload)
        assert replay == result
        assert updates == [method]

    asyncio.run(scenario())


def test_live_claim_renewal_prevents_reclaim_until_renewed_lease_expires() -> None:
    async def scenario() -> None:
        database = _FakeDatabase()
        store = _store(database, lease_seconds=30)
        preview = await _persist(store, key="renew-lease")
        first = await store.claim_confirmation(
            run_id=preview["run_id"],
            org_id="local",
            user_id="user-1",
            token="preview-token",
            base_revision=4,
        )

        database.advance(seconds=20)
        renewed = await store.renew_claim(
            run_id=preview["run_id"],
            org_id="local",
            user_id="user-1",
            claim_id=first["apply_claim_id"],
        )
        database.advance(seconds=20)
        with pytest.raises(RuntimeError, match="active apply lease"):
            await store.claim_confirmation(
                run_id=preview["run_id"],
                org_id="local",
                user_id="user-1",
                token="preview-token",
                base_revision=4,
            )

        assert renewed["apply_claim_id"] == first["apply_claim_id"]
        database.advance(seconds=11)
        reclaimed = await store.claim_confirmation(
            run_id=preview["run_id"],
            org_id="local",
            user_id="user-1",
            token="preview-token",
            base_revision=4,
        )
        assert reclaimed["apply_claim_id"] != first["apply_claim_id"]
        assert reclaimed["apply_attempt_count"] == 2

    asyncio.run(scenario())


def test_ramp_retry_follows_only_the_owned_confirmation_without_applying_twice() -> None:
    async def scenario() -> None:
        store = _store(_FakeDatabase(), lease_seconds=30)
        request = dict(import_type="source_ramp", filename="lines.zip", org_id="local",
                       import_mode="snapshot", form_key="construction_ramp",
                       snapshot_mode="complete_form", identity_version="ramp.identity.v2",
                       project_ids=[], actor_session_id="session-1", idempotency_key="concurrent-ramp",
                       base_revision=2, operation_id="operation-2", diagnostics_id="diagnostics-2")
        preview = await store.persist_preview(
            import_type="source_ramp", user_id="user-1", project_ids=(), org_id="local",
            actor_session_id="session-1", idempotency_key="concurrent-ramp", base_revision=2,
            file_hash="c" * 64, file_bytes=3, parser_version="parser-1", preview_token="owned",
            preview_report={"rows": 1}, preview_metadata={"request": request},
            upload_payload=b"zip", parsed_state={},
        )
        identity = dict(run_id=preview["run_id"], org_id="local", user_id="user-1",
                        base_revision=2, token="owned")
        await store.claim_confirmation(**identity)
        state = {"status": "applying", "live": False}

        async def status(**owner):
            assert owner == identity
            return state

        store.ramp_confirmation_status = status
        service = SecureImportService(repository=None, org_id="local", lifecycle_store=store)
        arguments = dict(run_id=preview["run_id"], org_id="local", token="owned", base_revision=2,
                         user=UserContext(user_id="user-1", role="super_admin", project_ids=[]),
                         apply=lambda *_: pytest.fail("must not apply twice"))
        with pytest.raises(RuntimeError, match="active apply lease"):
            await service.confirm(**arguments)
        state.update(status="succeeded", result={"revision": 3})
        assert await service.confirm(**arguments) == {"revision": 3}
        with pytest.raises((RuntimeError, ValueError), match="token"):
            await service.confirm(**{**arguments, "token": "wrong"})

    asyncio.run(scenario())


def test_concurrent_live_confirm_invokes_domain_apply_only_once() -> None:
    async def scenario() -> None:
        database = _FakeDatabase()
        store = _store(database, lease_seconds=30)
        preview = await store.persist_preview(
            org_id="local",
            user_id="user-1",
            actor_session_id="session-1",
            import_type="project_master",
            project_ids=("project-1",),
            idempotency_key="concurrent-live",
            base_revision=0,
            file_hash="1c980b22bca31941462855e560db3053e7772efb4b8bc7c4d5d8bb799a1abc6c",
            file_bytes=4,
            parser_version="parser-1",
            preview_token="preview-token",
            preview_report={"rows": 1},
            preview_metadata={
                "parsed_fingerprint": _parsed_fingerprint(ParsedImportFile(
                    import_type="project_master", entity_type="project_master",
                    rows=[{"project_id": "project-1"}],
                ), legacy_state=True),
                "request": {
                    "import_type": "project_master",
                    "filename": "projects.xlsx",
                    "org_id": "local",
                    "project_ids": ["project-1"],
                    "actor_session_id": "session-1",
                    "idempotency_key": "concurrent-live",
                    "base_revision": 0,
                    "operation_id": "operation-1",
                    "diagnostics_id": "diagnostics-1",
                },
            },
            upload_payload=b"xlsx",
            parsed_state={
                "import_type": "project_master",
                "entity_type": "project_master",
                "rows": [{"project_id": "project-1"}],
            },
        )
        service = SecureImportService(
            repository=None,
            org_id="local",
            lifecycle_store=store,
        )
        apply_started = asyncio.Event()
        release_apply = asyncio.Event()
        attempts: list[str] = []

        async def apply(_parsed, _run, idempotency_key: str):
            attempts.append(idempotency_key)
            apply_started.set()
            await release_apply.wait()
            return {"ok": True, "idempotency_key": idempotency_key}

        arguments = {
            "run_id": preview["run_id"],
            "token": "preview-token",
            "base_revision": 0,
            "user": UserContext(user_id="user-1", role="super_admin", project_ids=["project-1"]),
            "org_id": "local",
            "apply": apply,
        }
        first = asyncio.create_task(service.confirm(**arguments))
        started = asyncio.create_task(apply_started.wait())
        try:
            done, _ = await asyncio.wait(
                {first, started}, timeout=5, return_when=asyncio.FIRST_COMPLETED
            )
            if first in done:
                await first  # Surface authorization/setup errors instead of hanging.
            assert started in done, "domain apply did not start"
            with pytest.raises(RuntimeError, match="active apply lease"):
                await asyncio.wait_for(
                    service.confirm(**arguments),
                    timeout=1,
                )
        finally:
            release_apply.set()
            started.cancel()
            await asyncio.gather(started, return_exceptions=True)

        assert (await first)["ok"] is True
        assert attempts == ["concurrent-live"]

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
    assert "add column if not exists apply_claim_id uuid" in sql
    assert "add column if not exists apply_lease_until timestamptz" in sql
    assert "add column if not exists apply_attempt_count integer" in sql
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


def test_expired_claim_resumes_after_crash_with_same_business_idempotency_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_preview(monkeypatch)
    database = _FakeDatabase()
    apply_attempts: list[str] = []
    logical_writes: list[str] = []
    authoritative_results: dict[str, dict[str, Any]] = {}

    async def idempotent_apply(_parsed, _run, idempotency_key: str):
        apply_attempts.append(idempotency_key)
        if idempotency_key not in authoritative_results:
            logical_writes.append(idempotency_key)
            authoritative_results[idempotency_key] = {
                "ok": True,
                "idempotency_key": idempotency_key,
                "revision": 1,
            }
        return dict(authoritative_results[idempotency_key])

    crash_store = _CrashOnSuccessStore(database)
    preview = (
        TestClient(_production_app(database, idempotent_apply, lifecycle_store=crash_store))
        .post(
            "/imports/files",
            headers=_entry_headers(key="crash-window"),
            content=b"crash-window-xlsx",
        )
        .json()
    )
    path = f"/imports/files/{preview['run_id']}/confirm"
    body = {"preview_token": preview["preview_token"], "base_revision": 0}

    crashed = TestClient(
        _production_app(database, idempotent_apply, lifecycle_store=crash_store)
    ).post(path, headers=_entry_headers(), json=body)
    first_claim_id = database.rows[preview["run_id"]]["apply_claim_id"]
    live_retry = TestClient(_production_app(database, idempotent_apply)).post(
        path, headers=_entry_headers(), json=body
    )

    assert crashed.status_code == 409
    assert live_retry.status_code == 409
    assert apply_attempts == ["crash-window"]
    assert logical_writes == ["crash-window"]
    assert database.rows[preview["run_id"]]["status"] == "applying"

    database.advance(seconds=31)
    resumed_client = TestClient(_production_app(database, idempotent_apply))
    resumed = resumed_client.post(path, headers=_entry_headers(), json=body)
    replay = resumed_client.post(path, headers=_entry_headers(), json=body)
    stored = database.rows[preview["run_id"]]

    assert resumed.status_code == 200
    assert replay.status_code == 200
    assert replay.json() == resumed.json()
    assert apply_attempts == ["crash-window", "crash-window"]
    assert logical_writes == ["crash-window"]
    assert stored["status"] == "succeeded"
    assert stored["apply_claim_id"] != first_claim_id
    assert stored["apply_attempt_count"] == 2


def test_failed_apply_is_reclaimable_when_failure_recording_crashes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_preview(monkeypatch)
    database = _FakeDatabase()
    should_fail = True
    attempts: list[str] = []

    async def recoverable_apply(_parsed, _run, idempotency_key: str):
        nonlocal should_fail
        attempts.append(idempotency_key)
        if should_fail:
            raise RuntimeError("transient domain failure")
        return {"ok": True, "idempotency_key": idempotency_key, "revision": 1}

    crash_store = _CrashOnFailureStore(database)
    preview = (
        TestClient(_production_app(database, recoverable_apply, lifecycle_store=crash_store))
        .post(
            "/imports/files",
            headers=_entry_headers(key="failure-record-crash"),
            content=b"failure-record-crash-xlsx",
        )
        .json()
    )
    path = f"/imports/files/{preview['run_id']}/confirm"
    body = {"preview_token": preview["preview_token"], "base_revision": 0}

    failed = TestClient(
        _production_app(database, recoverable_apply, lifecycle_store=crash_store)
    ).post(path, headers=_entry_headers(), json=body)
    should_fail = False
    active_lease_retry = TestClient(_production_app(database, recoverable_apply)).post(
        path, headers=_entry_headers(), json=body
    )

    assert failed.status_code == 409
    assert active_lease_retry.status_code == 409
    assert attempts == ["failure-record-crash"]
    assert database.rows[preview["run_id"]]["status"] == "applying"

    database.advance(seconds=31)
    resumed = TestClient(_production_app(database, recoverable_apply)).post(
        path, headers=_entry_headers(), json=body
    )

    assert resumed.status_code == 200
    assert attempts == ["failure-record-crash", "failure-record-crash"]
    assert database.rows[preview["run_id"]]["status"] == "succeeded"


def test_production_app_restart_cancel_is_owned_and_idempotent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_preview(monkeypatch)
    database = _FakeDatabase()

    async def apply(_parsed, _run, _idempotency_key: str):
        raise AssertionError("cancelled import must not apply")

    preview = (
        TestClient(_production_app(database, apply))
        .post(
            "/imports/files",
            headers=_entry_headers(key="cancel-restart"),
            content=b"cancel-xlsx",
        )
        .json()
    )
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

    preview = (
        TestClient(_production_app(database, fail))
        .post(
            "/imports/files",
            headers=_entry_headers(key="failure-restart"),
            content=b"failure-xlsx",
        )
        .json()
    )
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
    assert stored["error"] == "RuntimeError: apply failed after restart"


def test_development_app_keeps_explicit_in_memory_lifecycle() -> None:
    app = create_app(Settings(runtime_environment="development"), auth_backend=_ProductionAuth())

    assert app.state.import_lifecycle_store is None
    assert app.state.secure_import_service._durable_lifecycle is None


def test_reservation_rejects_same_key_with_different_immutable_input() -> None:
    database = _FakeDatabase()
    store = _store(database)
    common = {
        "org_id": "org-1",
        "user_id": "user-1",
        "actor_session_id": "session-1",
        "import_type": "source_ramp",
        "project_ids": ("project-1",),
        "idempotency_key": "stable-key",
        "base_revision": 7,
        "file_hash": "a" * 64,
        "file_bytes": 3100,
        "request_metadata": {
            "import_mode": "snapshot",
            "form_key": "construction_ramp",
            "snapshot_mode": "complete_form",
            "identity_version": "ramp.identity.v2",
        },
    }

    first = asyncio.run(store.reserve_preview(**common))
    same_from_new_session = asyncio.run(
        store.reserve_preview(**{**common, "actor_session_id": "session-2"})
    )

    assert first["_created"] is True
    assert same_from_new_session["_created"] is False
    with pytest.raises(RuntimeError, match="different preview input"):
        asyncio.run(store.reserve_preview(**{**common, "file_hash": "b" * 64}))
    with pytest.raises(RuntimeError, match="different preview input"):
        asyncio.run(
            store.reserve_preview(
                **{
                    **common,
                    "request_metadata": {
                        **common["request_metadata"],
                        "form_key": "other_ramp",
                    },
                }
            )
        )
