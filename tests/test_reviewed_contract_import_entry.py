from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from business_api.file_imports import (
    ParsedImportFile,
    _reviewed_contract_receipt,
    _reviewed_contract_receipt_binding,
    apply_business_file_import,
)
from business_api.models import ImpactRule, UserContext
from business_api.reviewed_contract_source import source_digest, verify_reviewed_contract_source
from business_api.secure_file_imports import (
    ImportAuthorizationError,
    ImportConflictError,
    ImportRequest,
    SecureImportService,
)


def run(awaitable):
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        return runner.run(awaitable)


def test_source_hash_is_checked_against_official_capture(monkeypatch):
    records = [{"record_id": "recONE", "fields": {"Awarded": True}}]

    async def capture():
        return records, {"provider_total": 3, "awarded_count": 1}

    monkeypatch.setattr("business_api.reviewed_contract_source._capture_current_source", capture)
    rows = [{"_reviewed_lark_contract": True, "source_record": records[0],
             "source_snapshot_sha256": source_digest(records)}]
    result = run(verify_reviewed_contract_source(rows))
    assert result["selected_count"] == 1
    assert result["unselected_awarded_count"] == 0
    rows[0]["source_snapshot_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="source_changed_repreview_required"):
        run(verify_reviewed_contract_source(rows))


def test_forged_selected_record_is_rejected_even_with_current_capture_hash(monkeypatch):
    records = [{"record_id": "recONE", "fields": {"Awarded": True, "Negotiated / Final Amount": 50}}]

    async def capture():
        return records, {}

    monkeypatch.setattr("business_api.reviewed_contract_source._capture_current_source", capture)
    rows = [{"_reviewed_lark_contract": True,
             "source_record": {"record_id": "recONE", "fields": {"Awarded": True, "Negotiated / Final Amount": 500}},
             "source_snapshot_sha256": source_digest(records)}]
    with pytest.raises(ValueError, match="selected_source_record_changed"):
        run(verify_reviewed_contract_source(rows))


def test_v2_verifies_full_table_and_all_source_fields(monkeypatch):
    records = [
        {"record_id": "recONE", "fields": {"Awarded": True, "Previously omitted field": "source value"}},
        {"record_id": "recTWO", "fields": {"Awarded": False}},
    ]
    calls = []

    async def capture(*, complete=False):
        calls.append(complete)
        return records, {"provider_total": 2, "awarded_count": 1}

    monkeypatch.setattr("business_api.reviewed_contract_source._capture_current_source", capture)
    rows = [{"_reviewed_lark_contract": True, "reviewed_import_schema": "costflow.reviewed-lark-contracts.v2",
             "source_record": records[0], "source_snapshot_sha256": source_digest(records)}]
    receipt = run(verify_reviewed_contract_source(rows))
    assert calls == [True] and receipt["unselected_source_record_count"] == 1
    rows[0]["source_record"] = {"record_id": "recONE", "fields": {"Awarded": True}}
    with pytest.raises(ValueError, match="selected_source_record_changed"):
        run(verify_reviewed_contract_source(rows))


@pytest.mark.parametrize("alias_changed", [False, True])
def test_v2_alias_records_require_same_fresh_official_capture(monkeypatch, alias_changed):
    records = [
        {"record_id": "recONE", "fields": {"Awarded": True, "Negotiated / Final Amount": 14000}},
        {"record_id": "recTWO", "fields": {"Awarded": True, "Negotiated / Final Amount": 14000}},
        {"record_id": "recTHREE", "fields": {"Awarded": False}},
    ]

    async def capture(*, complete=False):
        assert complete is True
        return records, {"provider_total": 3, "awarded_count": 2}

    monkeypatch.setattr("business_api.reviewed_contract_source._capture_current_source", capture)
    alias = {**records[1], "fields": dict(records[1]["fields"])}
    if alias_changed:
        alias["fields"]["Negotiated / Final Amount"] = 28000
    rows = [{"_reviewed_lark_contract": True, "reviewed_import_schema": "costflow.reviewed-lark-contracts.v2",
             "source_record": records[0], "source_snapshot_sha256": source_digest(records),
             "reviewed_source_alias_records": [alias]}]
    if alias_changed:
        with pytest.raises(ValueError, match="selected_source_record_changed"):
            run(verify_reviewed_contract_source(rows))
    else:
        receipt = run(verify_reviewed_contract_source(rows))
        assert receipt["selected_count"] == 1
        assert receipt["selected_source_record_count"] == 2
        assert receipt["selected_alias_record_count"] == 1
        assert receipt["unselected_source_record_count"] == 1
        assert receipt["unselected_awarded_count"] == 0


def test_unassigned_project_cannot_bypass_scoped_preview_authority(monkeypatch):
    service = SecureImportService(repository=object(), org_id="local")
    parsed = ParsedImportFile(import_type="contract_ledger", entity_type="contract_ledger",
        source_kind="reviewed_lark_contracts", rows=[{"project_id": ""}])
    request = ImportRequest(import_type="contract_ledger", filename="contracts.json", org_id="local")
    user = UserContext(user_id="scoped-editor", org_id="local", role="editor", project_ids=["project-1"])
    with pytest.raises(ImportAuthorizationError, match="unassigned_requires_org_admin"):
        run(service._preview_report(request=request, parsed=parsed, payload=b"{}", user=user))


def test_exact_project_scope_is_required_before_source_or_database_access():
    service = SecureImportService(repository=object(), org_id="local")
    parsed = ParsedImportFile(import_type="contract_ledger", entity_type="contract_ledger",
        source_kind="reviewed_lark_contracts", rows=[{"project_id": "project-1"}])
    request = ImportRequest(import_type="contract_ledger", filename="contracts.json", org_id="local")
    with pytest.raises(ImportAuthorizationError, match="exact_project_scope_required"):
        run(service._preview_report(request=request, parsed=parsed, payload=b"{}"))


def test_reviewed_import_cannot_report_success_from_memory_fallback():
    user = UserContext(user_id="reviewer", org_id="local")
    parsed = ParsedImportFile(import_type="contract_ledger", entity_type="contract_ledger",
                              source_kind="reviewed_lark_contracts")
    impact = ImpactRule(operation="import", entity_type="contract_ledger", direct_tables=[],
                        read_models=[], compute_jobs=[], cache_scopes=[])
    with pytest.raises(ValueError, match="postgres_required"):
        run(apply_business_file_import(object(), parsed, user=user, impact=impact,
            operation_id="operation", diagnostics_id="diagnostics"))


class ReceiptCursor:
    def __init__(self, row):
        self.row = row
        self.statements = []

    async def execute(self, sql, args):
        self.statements.append((sql, args))

    async def fetchone(self):
        return self.row


def test_committed_receipt_recovers_original_ids_and_jobs_without_mutation():
    user = UserContext(user_id="reviewer", org_id="local")
    parsed = SimpleNamespace(rows=[{"source_identity": ["source", "record"]}])
    result = {"ok": True, "created_contract_ids": ["contract-one"], "queued_jobs": [{"job_id": "job-one"}]}
    cursor = ReceiptCursor({"user_id": user.user_id, "entity_key": "file_import:contract_ledger",
        "payload": _reviewed_contract_receipt_binding(parsed, user=user) | {"reviewed_contract_result": result}})
    assert run(_reviewed_contract_receipt(cursor, parsed, user=user, idempotency_key="original-key")) == result
    assert len(cursor.statements) == 1
    assert cursor.statements[0][0].startswith("select ")


@pytest.mark.parametrize("change", ["owner", "content", "receipt_missing"])
def test_recovery_refuses_wrong_owner_changed_content_or_incomplete_receipt(change):
    user = UserContext(user_id="reviewer", org_id="local")
    parsed = SimpleNamespace(rows=[{"source_identity": ["source", "record"]}])
    payload = _reviewed_contract_receipt_binding(parsed, user=user) | {"reviewed_contract_result": {"ok": True}}
    row = {"user_id": user.user_id, "entity_key": "file_import:contract_ledger", "payload": payload}
    if change == "owner":
        row["user_id"] = "another-reviewer"
    elif change == "content":
        payload["reviewed_contract_manifest_sha256"] = "0" * 64
    else:
        payload.pop("reviewed_contract_result")
    cursor = ReceiptCursor(row)
    with pytest.raises(ImportConflictError, match="owner_or_content_conflict"):
        run(_reviewed_contract_receipt(cursor, parsed, user=user, idempotency_key="original-key"))
    assert all(sql.startswith("select ") for sql, _args in cursor.statements)
