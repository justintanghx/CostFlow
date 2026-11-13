"""Recovery-policy tests with explicit storage doubles, never live-user evidence."""

import asyncio
import hashlib
import json
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest

from business_api.file_imports import ParsedImportFile
from business_api.import_lifecycle import PostgresImportLifecycleStore
from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.secure_file_imports import (
    ImportAuthorizationError,
    ImportConflictError,
    ImportRequest,
    _parsed_fingerprint,
)
from business_api.source_contract_confirmation import recover_expired_contract_preview
from tests.test_source_contract_import import manifest, parse


class Cursor:
    def __init__(self, existing):
        self.queries = []
        self.locked = {key: existing[key] for key in (
            "run_id", "file_hash", "file_bytes", "parser_version", "base_revision", "apply_claim_id",
        )}
        self.locked.update(status="applying", result=None, error=None, confirmed_at="confirmed",
                           lease_expired=True, parsed_fingerprint=existing["preview_metadata"]["parsed_fingerprint"])
        self.audit = self.journal = False
        self.revision = 1
        self.rotations = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def execute(self, query, params=None):
        self.queries.append(query)
        if "lifecycle:require_active_claim" in query:
            self.response = {"status": self.locked["status"], "claim_id": self.locked["apply_claim_id"],
                             "lease_live": not self.locked["lease_expired"]}
        elif "from file_import_runs" in query:
            self.response = dict(self.locked)
        elif "from business_mutations" in query:
            self.response = {"exists": True} if self.audit else None
        elif "from business_source_contract_rebuilds" in query:
            self.response = {"exists": True} if self.journal else None
        elif "from business_revisions" in query:
            self.response = {"revision": self.revision}
        elif query.startswith("update file_import_runs"):
            self.rotations += 1
            self.response = {"run_id": self.locked["run_id"]}
        else:
            assert "pg_advisory_xact_lock" in query
            self.response = None

    async def fetchone(self):
        return self.response


class Pool:
    def __init__(self, cursor):
        self.cur = cursor

    def connection(self):
        return self

    def cursor(self):
        return self.cur

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass


def setup_case():
    original = ImportRequest(import_type="contract_ledger", filename="source.json", org_id="local",
                             actor_session_id="old-session", idempotency_key="same-operation", base_revision=1)
    payload = json.dumps(manifest()).encode()
    parsed = parse()
    existing = {"run_id": "00000000-0000-0000-0000-000000000001", "user_id": "owner", "org_id": "local",
                "file_hash": hashlib.sha256(payload).hexdigest(), "file_bytes": len(payload),
                "parser_version": "test-parser", "base_revision": 1, "apply_claim_id": "original-claim",
                "preview_metadata": {"request": asdict(original), "parsed_fingerprint": _parsed_fingerprint(parsed)},
                "parsed_state": asdict(parsed), "upload_payload": payload, "preview_report": {"rows": 1}}
    cursor = Cursor(existing)
    pool = Pool(cursor)
    repository = PostgresBusinessRepository("postgresql://unused")
    repository._pool = pool
    store = PostgresImportLifecycleStore("postgresql://unused", connection_pool=pool)
    calls = []
    user = UserContext(user_id="owner", org_id="local", role="admin")

    async def permission_rules(**kwargs):
        calls.append("permission")
        return []

    async def reauthorize():
        calls.append("current-session")
        return user

    repository.permission_rules = permission_rules
    service = SimpleNamespace(_repository=repository, _durable_lifecycle=store)
    return service, user, original, existing, cursor, calls, reauthorize


def test_recovery_rotates_only_secret_and_requires_fresh_explicit_confirmation():
    service, user, original, existing, cursor, calls, reauthorize = setup_case()
    before = dict(existing)
    request = replace(original, actor_session_id="current-session", operation_id="new-http", diagnostics_id="new-diag")
    result = asyncio.run(recover_expired_contract_preview(
        service, user=user, request=request, existing=existing, reauthorize=reauthorize))
    assert result["status"] == "recovery_confirmation_required" and result["preview_token"]
    assert result["run_id"] == existing["run_id"]
    assert result["recovery"] == {"kind": "expired_contract_apply", "persisted_status": "applying", "requires_confirmation": True}
    assert existing == before and cursor.rotations == 1
    assert calls == ["current-session", "permission"]
    update = next(query for query in cursor.queries if query.startswith("update"))
    assert "set preview_token_hash=%s,updated_at=now()" in update
    assert "set status" not in update and "apply_attempt_count" not in update


@pytest.mark.parametrize("change", ["live", "new_claim", "changed_input", "wrong_owner", "stale_revision", "audit", "payload", "role", "no_reauthorization", "session_changed"])
def test_recovery_fails_closed_without_rotation(change):
    service, user, request, existing, cursor, _calls, reauthorize = setup_case()
    if change == "live":
        cursor.locked["lease_expired"] = False
    elif change == "new_claim":
        cursor.locked["apply_claim_id"] = "new-claim"
    elif change == "changed_input":
        request = replace(request, filename="different.json")
    elif change == "wrong_owner":
        existing["user_id"] = "other"
    elif change == "stale_revision":
        cursor.revision = 2
    elif change == "audit":
        cursor.audit = True
    elif change == "payload":
        existing["upload_payload"] = b"changed"
    elif change == "role":
        user = user.model_copy(update={"role": "editor"})
    elif change == "no_reauthorization":
        reauthorize = None
    elif change == "session_changed":
        async def reauthorize():
            return user.model_copy(update={"user_id": "other"})
    with pytest.raises((ImportConflictError, ImportAuthorizationError, RuntimeError)):
        asyncio.run(recover_expired_contract_preview(
            service, user=user, request=request, existing=existing, reauthorize=reauthorize))
    assert cursor.rotations == 0


def test_recovery_never_replays_preexisting_rebuild_journal():
    service, user, request, existing, cursor, _calls, reauthorize = setup_case()
    parsed = ParsedImportFile(**existing["parsed_state"])
    parsed.source_metadata.update(mode="replace_all_recoverable", expected_ledger_hash="a" * 64)
    existing["parsed_state"] = asdict(parsed)
    fingerprint = _parsed_fingerprint(parsed)
    existing["preview_metadata"]["parsed_fingerprint"] = fingerprint
    cursor.locked["parsed_fingerprint"] = fingerprint
    cursor.journal = True
    with pytest.raises(ImportConflictError, match="unconfirmed"):
        asyncio.run(recover_expired_contract_preview(
            service, user=user, request=request, existing=existing, reauthorize=reauthorize))
    assert cursor.rotations == 0


@pytest.mark.parametrize("active,require_live", [(True, True), (False, True), (False, False)])
def test_native_claim_fence_is_current_and_uses_compact_locked_read(active, require_live):
    service, _user, _request, existing, cursor, _calls, _reauthorize = setup_case()
    cursor.locked["lease_expired"] = not active
    async def check():
        await service._durable_lifecycle.require_active_claim_in_transaction(
            cursor, run_id=existing["run_id"], org_id="local", user_id="owner", claim_id="original-claim",
            require_live=require_live)
    if active or not require_live:
        asyncio.run(check())
    else:
        with pytest.raises(RuntimeError, match="authoritative"):
            asyncio.run(check())
    query = cursor.queries[-1]
    assert "for update" in query and "clock_timestamp()" in query
    assert "parsed_state" not in query and "upload_payload" not in query


@pytest.mark.parametrize("committed", [True, False])
def test_native_atomic_commit_is_reconciled_after_heartbeat_failure(monkeypatch, committed):
    from business_api import secure_file_imports as module

    _service, user, request, existing, _cursor, _calls, reauthorize = setup_case()
    existing.update(status="applying", created_at="", preview_report={})
    result = {"ok": True, "audit_id": "committed-audit", "rows_imported": 1}
    failed = []

    class Store:
        async def load(self, *args, **kwargs):
            return existing

        async def claim_confirmation(self, **kwargs):
            return existing

        async def successful_claim_result(self, **kwargs):
            assert kwargs == {"run_id": existing["run_id"], "org_id": "local",
                              "user_id": "owner", "claim_id": "original-claim"}
            return result if committed else None

        async def mark_failed(self, **kwargs):
            failed.append(kwargs)

    async def authorize(**kwargs):
        pass

    async def completed_but_renewal_lost(**kwargs):
        raise RuntimeError("import apply lease heartbeat failed")

    service = module.SecureImportService(repository=object(), org_id="local", lifecycle_store=Store())
    service.authorize = authorize
    monkeypatch.setattr(module, "_invoke_apply_with_lease", completed_but_renewal_lost)
    call = service.confirm(run_id=existing["run_id"], token="synthetic-preview", base_revision=1,
                           user=user, org_id="local", actor_session_id="current-session",
                           reauthorize=reauthorize, apply=lambda *args: None)
    if committed:
        assert asyncio.run(call) == result
        assert not failed
    else:
        with pytest.raises(RuntimeError, match="heartbeat failed"):
            asyncio.run(call)
        assert len(failed) == 1


def test_expired_old_claim_cannot_renew_after_recovery_prompt():
    service, user, request, existing, cursor, _calls, reauthorize = setup_case()
    result = asyncio.run(recover_expired_contract_preview(
        service, user=user, request=request, existing=existing, reauthorize=reauthorize))
    assert result["status"] == "recovery_confirmation_required"

    class RenewalCursor(Cursor):
        async def execute(self, query, params=None):
            assert "and apply_lease_until > clock_timestamp()" in query
            assert "set apply_lease_until = clock_timestamp()" in query
            # The lease is expired. PostgreSQL's conditional UPDATE returns no row.
            self.response = None

    class Connection(Pool):
        pass

    async def connect(_dsn):
        return Connection(RenewalCursor(existing))

    store = PostgresImportLifecycleStore("postgresql://unused", connect=connect)
    with pytest.raises(RuntimeError, match="no longer authoritative"):
        asyncio.run(store.renew_claim(run_id=existing["run_id"], org_id="local",
                                     user_id="owner", claim_id=existing["apply_claim_id"]))
    # The old claim cannot acquire the business-write fence either.
    with pytest.raises(RuntimeError, match="no longer authoritative"):
        asyncio.run(store.require_active_claim_in_transaction(
            cursor, run_id=existing["run_id"], org_id="local", user_id="owner",
            claim_id=existing["apply_claim_id"]))

    class FailureCursor(Cursor):
        async def execute(self, query, params=None):
            if "lifecycle:mark_failed" in query:
                assert "and apply_lease_until > clock_timestamp()" in query
                self.response = None
            else:
                await super().execute(query, params)

    async def failed_connect(_dsn):
        return Connection(FailureCursor(existing))

    failed_store = PostgresImportLifecycleStore("postgresql://unused", connect=failed_connect)
    with pytest.raises(RuntimeError, match="state changed"):
        asyncio.run(failed_store.mark_failed(run_id=existing["run_id"], org_id="local",
                                            user_id="owner", claim_id=existing["apply_claim_id"],
                                            error="stale renewal rejected"))
