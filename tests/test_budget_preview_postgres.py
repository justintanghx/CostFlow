"""Opt-in real PostgreSQL checks; the DSN must target the isolated local fixture."""
import asyncio
import hashlib
import json
import os
import selectors
import sys
from dataclasses import asdict, replace
from urllib.parse import urlsplit

import psycopg
import pytest
from psycopg.rows import dict_row

from business_api.file_imports import ParsedImportFile
from business_api.import_lifecycle import PostgresImportLifecycleStore
from business_api.models import UserContext
from business_api.repository import InMemoryBusinessRepository
from business_api.secure_file_imports import ImportRequest, SecureImportService

DSN = os.environ.get("BUDGET_PREVIEW_PG_DSN", "")
pytestmark = [
    pytest.mark.gate_c,
    pytest.mark.skipif(not DSN, reason="isolated budget-preview PostgreSQL fixture required"),
]


def run(coroutine):
    if sys.platform == "win32":
        return asyncio.run(coroutine, loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()))
    return asyncio.run(coroutine)


class BudgetService(SecureImportService):
    async def _preview_report(self, **_kwargs):
        return {"rows": 1}


def fixture_values(key):
    address = urlsplit(DSN)
    assert address.hostname == "127.0.0.1" and address.path == "/budget_preview_test"
    request = ImportRequest(import_type="project_budget", filename="synthetic.xlsx", org_id="org",
                            actor_session_id="active", idempotency_key=key, base_revision=7,
                            operation_id="original-operation", diagnostics_id="original-diagnostic")
    user = UserContext(user_id="owner", org_id="org", role="super_admin")
    return PostgresImportLifecycleStore(DSN), request, user, b"synthetic budget content"


async def reserve(store, request, user, payload):
    return await store.reserve_preview(
        org_id=request.org_id, user_id=user.user_id, actor_session_id=request.actor_session_id,
        import_type=request.import_type, project_ids=request.project_ids,
        idempotency_key=request.idempotency_key, base_revision=request.base_revision,
        file_hash=hashlib.sha256(payload).hexdigest(), file_bytes=len(payload),
        request_metadata=asdict(request),
    )


async def close(store):
    await store._pool.close()


def test_postgres_restart_recovers_persisted_preview_with_one_owner(monkeypatch):
    monkeypatch.setattr("business_api.secure_file_imports.parse_import_path",
                        lambda **_kwargs: ParsedImportFile("project_budget", "project_budget_version"))

    async def scenario():
        store, request, user, payload = fixture_values("persisted-original")
        try:
            row = await reserve(store, request, user, payload)
            identity = dict(run_id=row["run_id"], org_id="org", user_id="owner")
            async with store.validation_guard(**identity) as cursor:
                assert cursor is not None
                async with store.validation_guard(**identity) as competitor:
                    assert competitor is None
                await store.retain_validation_input(**identity, upload_payload=payload, validation_cursor=cursor)
                # A separate session sees the upload before parsing completes.
                visible = await store.load(row["run_id"], org_id="org", user_id="owner")
                assert visible["upload_payload"] == payload and visible["status"] == "validating"
                with pytest.raises(KeyError):
                    await store.load(row["run_id"], org_id="org", user_id="other", validation_cursor=cursor)
            # The old validator has exited; a fresh service resumes the same identity.
            service = BudgetService(repository=InMemoryBusinessRepository(), org_id="org", lifecycle_store=store)
            resumed = await service.resume_preview(user=user, request=replace(request, actor_session_id="new-active"))
            assert resumed["status"] == "awaiting_confirmation" and resumed["preview_token"]
            after = await store.load(row["run_id"], org_id="org", user_id="owner")
            assert after["confirmed_at"] is None and after["apply_attempt_count"] == 0
            assert after["preview_metadata"]["request"] == json.loads(json.dumps(asdict(request)))
        finally:
            await close(store)

    run(scenario())


def test_postgres_legacy_missing_payload_accepts_only_explicit_bound_file(monkeypatch):
    monkeypatch.setattr("business_api.secure_file_imports.parse_import_path",
                        lambda **_kwargs: ParsedImportFile("project_budget", "project_budget_version"))

    async def scenario():
        store, request, user, payload = fixture_values("legacy-missing-payload")
        try:
            row = await reserve(store, request, user, payload)
            connection = await psycopg.AsyncConnection.connect(DSN, autocommit=True)
            async with connection:
                await connection.execute("update file_import_runs set upload_payload=null where run_id=%s", (row["run_id"],))
            service = BudgetService(repository=InMemoryBusinessRepository(), org_id="org", lifecycle_store=store)
            before = await store.load(row["run_id"], org_id="org", user_id="owner")
            lookup = await service.resume_preview(user=user, request=request)
            assert lookup["recovery"] == "file_required"
            assert (await store.load(row["run_id"], org_id="org", user_id="owner")) == before

            async def stream():
                yield payload

            async def no_apply(*_args):
                pytest.fail("preview recovery must not apply business data")

            preview = await service.preview_async_stream(user=user, request=request, stream=stream(), apply=no_apply)
            assert preview["run_id"] == row["run_id"] and preview["status"] == "awaiting_confirmation"
            after = await store.load(row["run_id"], org_id="org", user_id="owner")
            assert after["apply_attempt_count"] == 0 and after["confirmed_at"] is None
        finally:
            await close(store)

    run(scenario())


def test_postgres_cancel_stays_available_while_validator_owns_session():
    async def scenario():
        store, request, user, payload = fixture_values("cancel-during-validation")
        try:
            row = await reserve(store, request, user, payload)
            identity = dict(run_id=row["run_id"], org_id="org", user_id="owner")
            async with store.validation_guard(**identity) as cursor:
                assert cursor is not None
                await store.retain_validation_input(**identity, upload_payload=payload, validation_cursor=cursor)
                cancelled = await store.cancel(row["run_id"], org_id="org", user_id="owner")
                assert cancelled["status"] == "cancelled"
                completed = await store.complete_reserved_preview(
                    **identity, preview_token="synthetic-token", parser_version="synthetic",
                    preview_report={}, preview_metadata={"request": asdict(request)},
                    upload_payload=payload, parsed_state={}, validation_cursor=cursor,
                )
                assert completed["status"] == "cancelled"
        finally:
            await close(store)

    run(scenario())


def test_postgres_lost_validation_session_cannot_publish():
    async def scenario():
        store, request, user, payload = fixture_values("lost-validation-session")
        try:
            row = await reserve(store, request, user, payload)
            identity = dict(run_id=row["run_id"], org_id="org", user_id="owner")
            with pytest.raises(psycopg.OperationalError):
                async with store.validation_guard(**identity) as cursor:
                    await store.retain_validation_input(**identity, upload_payload=payload, validation_cursor=cursor)
                    await cursor.execute("select pg_backend_pid() as pid")
                    pid = (await cursor.fetchone())["pid"]
                    admin = await psycopg.AsyncConnection.connect(DSN, autocommit=True, row_factory=dict_row)
                    async with admin:
                        await admin.execute("select pg_terminate_backend(%s)", (pid,))
                    await store.complete_reserved_preview(
                        **identity, preview_token="synthetic-token", parser_version="synthetic",
                        preview_report={}, preview_metadata={"request": asdict(request)},
                        upload_payload=payload, parsed_state={}, validation_cursor=cursor,
                    )
            unchanged = await store.load(row["run_id"], org_id="org", user_id="owner")
            assert unchanged["status"] == "validating" and unchanged["apply_attempt_count"] == 0
            async with store.validation_guard(**identity) as successor:
                assert successor is not None
        finally:
            await close(store)

    run(scenario())
