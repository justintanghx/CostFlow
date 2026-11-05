"""Reviewed-contract HTTP acceptance with real PostgreSQL and default apply.

Authentication/session identities are controlled test fixtures. Only the source
network capture is replaced by synthetic records; upload, confirmation, actor
propagation, authorization, database writes and HTTP readback use real code.
"""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from psycopg import Connection

from business_api.app import create_app
from business_api.auth import AuthError
from business_api.config import Settings
from business_api.import_lifecycle import PostgresImportLifecycleStore
from business_api.models import UserContext
from business_api.reviewed_contract_import import SCHEMA_V2, SOURCE_SCOPE, target_project_hash
from business_api.reviewed_contract_source import source_digest
from business_api.sessions import SessionCheckError
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_reviewed_contract_import_postgres import (
    _lifecycle,
    _seed_manifest,
    _state,
)
from tests.test_reviewed_contract_import_postgres import (
    reviewed_dsn as _reviewed_dsn,
)

postgres_dsn = _postgres_dsn
reviewed_dsn = _reviewed_dsn
pytestmark = [
    pytest.mark.gate_c,
    pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True),
]

OWNER = "reviewed-http-owner"
OTHER = "reviewed-http-other"
PROJECT = "reviewed-project-1"


class _ControlledAuth:
    """Test tokens never leave the in-process ASGI test client."""

    def __init__(self, *, role="editor", project_ids=(PROJECT,)):
        self.users = {
            "synthetic-owner": UserContext(
                user_id=OWNER, org_id="local", role=role, project_ids=list(project_ids),
            ),
            "synthetic-other": UserContext(
                user_id=OTHER, org_id="local", role="editor", project_ids=[PROJECT],
            ),
        }

    async def user_from_bearer(self, token):
        if token not in self.users:
            raise AuthError("unknown synthetic test identity")
        return self.users[token].model_copy(deep=True)


class _ControlledSessions:
    async def require_active(self, *, user, session_id):
        owners = {"synthetic-owner-session": OWNER, "synthetic-other-session": OTHER}
        if owners.get(session_id) != user.user_id:
            raise SessionCheckError("session_revoked", "synthetic session is not owned by this actor")


def _headers(*, other=False, **overrides):
    actor = "other" if other else "owner"
    return {
        "Authorization": f"Bearer synthetic-{actor}",
        "X-CostFlow-Actor-Session-Id": f"synthetic-{actor}-session",
        "X-CostFlow-Org-Id": "local",
        "X-CostFlow-Import-Type": "contract_ledger",
        "X-CostFlow-Filename": "reviewed-contracts.json",
        "X-CostFlow-Project-Ids": PROJECT,
        "X-CostFlow-Base-Revision": "0",
        "Idempotency-Key": "reviewed-http-import",
        "X-CostFlow-Client-Version": "2.2.1",
        "X-CostFlow-Operation-Id": "reviewed-http-operation",
        "X-CostFlow-Diagnostics-Id": "reviewed-http-diagnostics",
        **overrides,
    }


def _app(dsn, auth):
    # Deliberately do not supply secure_import_apply: this tests create_app's
    # default callback and its actual propagation of the authenticated actor.
    return create_app(
        Settings(business_db_dsn=dsn, active_session_enforcement_enabled=False),
        auth_backend=auth, session_checker=_ControlledSessions(),
        import_lifecycle_store=PostgresImportLifecycleStore(dsn),
    )


def _preview(client, manifest):
    response = client.post("/imports/files", content=json.dumps(manifest).encode(), headers=_headers())
    assert response.status_code == 200, response.text
    previewed = response.json()
    assert previewed["status"] == "awaiting_confirmation"
    assert previewed["report"]["reviewed_contract_import"]["new_count"] == 1
    return previewed


def _confirm(client, previewed, *, other=False):
    return client.post(
        f"/imports/files/{previewed['run_id']}/confirm", headers=_headers(other=other),
        json={"preview_token": previewed["preview_token"], "base_revision": 0},
    )


def test_http_v2_registers_unassigned_unknown_amount_and_preserves_source_conflict(reviewed_dsn, monkeypatch):
    original, _source = _seed_manifest(reviewed_dsn, monkeypatch)
    old = original["rows"][0]
    snapshot_hash = target_project_hash({"heads": [], "lines": [], "overrides": []})
    rows = [{key: old[key] for key in (
        "source_identity", "source_record", "project_id", "project_name", "project_revision",
        "vendor_id", "vendor_name", "vendor_revision", "currency") }]
    rows[0].update(contract_amount=old["final_amount"], amount_field="Negotiated / Final Amount",
                   vendor_field="Awarded Bidder", allocations=[], expected_target_ledger_hash=snapshot_hash)
    for record_id, winner in (("recUnknown", ""), ("recConflicting", "Rejected")):
        fields = {"Awarded": True, "PROJECT": "Source project awaiting recognition",
                  "Description": record_id}
        if winner:
            fields["Awarded Bidder"] = winner
        rows.append({"source_identity": [*SOURCE_SCOPE, record_id],
            "source_record": {"record_id": record_id, "fields": fields},
            "project_id": "", "project_name": fields["PROJECT"], "project_revision": None,
            "vendor_id": "", "vendor_name": winner, "vendor_revision": None,
            "contract_amount": None, "amount_field": None,
            "vendor_field": "Awarded Bidder" if winner else None, "currency": "USD",
            "allocations": [], "expected_target_ledger_hash": snapshot_hash})
    source = [row["source_record"] for row in rows]
    source.append({"record_id": "recNotAwarded", "fields": {"Awarded": False}})
    captures = []

    async def full_capture(*, complete=False):
        captures.append(complete)
        return source, {"provider_total": 4, "awarded_count": 3}

    monkeypatch.setattr("business_api.reviewed_contract_source._capture_current_source", full_capture)
    manifest = {"schema": SCHEMA_V2, "source_snapshot_sha256": source_digest(source), "rows": rows}
    with TestClient(_app(reviewed_dsn, _ControlledAuth(role="admin", project_ids=())),
                    raise_server_exceptions=False,
                    backend_options={"loop_factory": asyncio.SelectorEventLoop}) as client:
        preview = client.post("/imports/files", content=json.dumps(manifest).encode(), headers=_headers())
        assert preview.status_code == 200, preview.text
        report = preview.json()["report"]["reviewed_contract_import"]
        assert (report["new_count"], report["conflict_count"]) == (2, 1)
        result = _confirm(client, preview.json())
        assert result.status_code == 200, result.text
        receipt = result.json()
        assert receipt["rows_imported"] == len(receipt["created_contract_ids"]) == 2
        assert receipt["rows_skipped"] == 1
        assert receipt["created_line_ids"] == [] and len(receipt["conflicts"]) == 1
        state = _state(reviewed_dsn)
        assert len(state["cloud_contract_ledger"]) == 2
        assert state["cloud_contract_ledger_lines"] == []
        readback = client.get("/read-models/contract-ledger", headers=_headers())
        assert readback.status_code == 200, readback.text
        contracts = readback.json()["payload"]["contracts"]
        unknown, = [row for row in contracts if not row.get("project_id")]
        assert unknown["contract_amount"] is None
        assert unknown["project_name"] == "Source project awaiting recognition"
        assert captures == [True, True]
        replay = _confirm(client, preview.json())
        assert replay.status_code == 200 and replay.json() == receipt
        assert _state(reviewed_dsn) == state


@pytest.mark.parametrize("role,project_ids", [("editor", (PROJECT,)), ("super_admin", ())])
def test_http_default_apply_preserves_actor_and_reads_back_contract(
    reviewed_dsn, monkeypatch, role, project_ids,
):
    manifest, source = _seed_manifest(reviewed_dsn, monkeypatch)
    auth = _ControlledAuth(role=role, project_ids=project_ids)
    before = _state(reviewed_dsn)
    with TestClient(_app(reviewed_dsn, auth), raise_server_exceptions=False,
                    backend_options={"loop_factory": asyncio.SelectorEventLoop}) as client:
        previewed = _preview(client, manifest)
        assert _state(reviewed_dsn) == before
        pending = _lifecycle(reviewed_dsn, previewed["run_id"])
        assert pending["user_id"] == OWNER and pending["org_id"] == "local"
        assert pending["project_ids"] == [PROJECT]

        response = _confirm(client, previewed)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["rows_imported"] == 1
        assert result["publication_mode"] == "reviewed_subset_append_only"
        stored = _state(reviewed_dsn)
        head, = stored["cloud_contract_ledger"]
        line, = stored["cloud_contract_ledger_lines"]
        binding, = stored["business_api_entity_bindings"]
        audit, = stored["business_mutations"]
        assert head["id"] == line["contract_id"] == binding["entity_id"]
        assert result["created_contract_ids"] == [head["id"]]
        assert result["created_line_ids"] == [line["id"]]
        assert head["org_id"] == line["org_id"] == binding["org_id"] == "local"
        assert head["project_id"] == line["project_id"] == PROJECT
        assert head["vendor_id"] == manifest["rows"][0]["vendor_id"]
        assert Decimal(str(head["contract_amount"])) == Decimal(str(line["split_amount"])) == Decimal("12001.25")
        assert head["award_status"] == "中标"
        assert audit["user_id"] == OWNER
        assert audit["actor_session_id"] == "synthetic-owner-session"
        assert binding["provider_identity"] == manifest["rows"][0]["source_identity"]
        assert len(stored["business_compute_jobs"]) == 2
        assert {job["job_id"] for job in stored["business_compute_jobs"]} == {
            job["job_id"] for job in result["queued_jobs"]
        }

        readback = client.get("/read-models/contract-ledger", headers=_headers(),
                              params={"project_ids": PROJECT})
        assert readback.status_code == 200, readback.text
        envelope = readback.json()
        assert envelope["read_model"] == "contract_ledger"
        returned, = envelope["payload"]["contracts"]
        assert returned["id"] == head["id"]
        assert returned["project_id"] == PROJECT
        assert Decimal(str(returned["contract_amount"])) == Decimal("12001.25")
        assert Decimal(str(returned["allocation_difference"])) == 0
        assert returned["award_status"] == "中标"
        assert envelope["payload"]["lines"], "HTTP readback must expose the persisted allocation"
        saved = _lifecycle(reviewed_dsn, previewed["run_id"])
        assert saved["status"] == "succeeded" and saved["result"] == result
        assert saved["apply_attempt_count"] == 1
        assert source["calls"] == 2


@pytest.mark.parametrize("withdrawal", ["permission_rule", "project_scope", "organization"])
def test_http_confirm_rechecks_current_authority_before_claim(reviewed_dsn, monkeypatch, withdrawal):
    manifest, source = _seed_manifest(reviewed_dsn, monkeypatch)
    auth = _ControlledAuth()
    with TestClient(_app(reviewed_dsn, auth), raise_server_exceptions=False,
                    backend_options={"loop_factory": asyncio.SelectorEventLoop}) as client:
        if withdrawal in {"project_scope", "organization"}:
            # Out-of-scope uploads are rejected before a durable preview or a
            # source capture exists. Then obtain a valid preview for revocation.
            overrides = ({"X-CostFlow-Project-Ids": "outside-owner-scope"}
                         if withdrawal == "project_scope" else {"X-CostFlow-Org-Id": "foreign-test-org"})
            initial = _state(reviewed_dsn)
            rejected = client.post("/imports/files", content=json.dumps(manifest).encode(),
                                   headers=_headers(**overrides))
            assert rejected.status_code == 403, rejected.text
            assert rejected.json()["code"] == "business_permission_denied"
            assert source["calls"] == 0 and _state(reviewed_dsn) == initial
            with Connection.connect(reviewed_dsn) as connection:
                assert connection.execute("select count(*) from file_import_runs").fetchone()[0] == 0

        previewed = _preview(client, manifest)
        if withdrawal == "permission_rule":
            with Connection.connect(reviewed_dsn) as connection:
                connection.execute("insert into cloud_permission_rules(id,org_id,subject_type,subject_id,"
                                   "scope_type,action,effect,revision,is_deleted) "
                                   "values('deny-reviewed-http','local','user',%s,'global',"
                                   "'import_contract_ledger','deny',1,0)", (OWNER,))
        elif withdrawal == "project_scope":
            auth.users["synthetic-owner"] = auth.users["synthetic-owner"].model_copy(
                update={"project_ids": []},
            )
        else:
            # Keep the same authenticated user ID/session and local request
            # header: the current actor's organization must still be checked.
            auth.users["synthetic-owner"] = auth.users["synthetic-owner"].model_copy(
                update={"org_id": "foreign-test-org"},
            )
        before = _state(reviewed_dsn)
        captures = source["calls"]
        rejected = _confirm(client, previewed)
        assert rejected.status_code == 403, rejected.text
        assert rejected.json()["code"] == "business_permission_denied"
        assert _state(reviewed_dsn) == before
        assert source["calls"] == captures
        pending = _lifecycle(reviewed_dsn, previewed["run_id"])
        assert pending["status"] == "awaiting_confirmation"
        assert pending["apply_attempt_count"] == 0 and pending["result"] is None


def test_http_other_authenticated_actor_cannot_confirm_owned_preview(reviewed_dsn, monkeypatch):
    manifest, source = _seed_manifest(reviewed_dsn, monkeypatch)
    auth = _ControlledAuth()
    with TestClient(_app(reviewed_dsn, auth), raise_server_exceptions=False,
                    backend_options={"loop_factory": asyncio.SelectorEventLoop}) as client:
        previewed = _preview(client, manifest)
        before, captures = _state(reviewed_dsn), source["calls"]
        rejected = _confirm(client, previewed, other=True)
        assert rejected.status_code == 404, rejected.text
        assert rejected.json()["code"] == "import_not_found"
        assert _state(reviewed_dsn) == before and source["calls"] == captures
        pending = _lifecycle(reviewed_dsn, previewed["run_id"])
        assert pending["user_id"] == OWNER and pending["status"] == "awaiting_confirmation"
        assert pending["apply_attempt_count"] == 0 and pending["result"] is None
