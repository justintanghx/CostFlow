"""Real database-login import, atomic failure and receipt recovery."""
from __future__ import annotations

import json
from copy import deepcopy

import pytest
from psycopg import Connection

from business_api.file_imports import (
    ParsedImportFile,
    apply_reviewed_contract_import_as_database_principal,
)
from business_api.impact import ImpactGraph
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.reviewed_contract_import import (
    REGISTRATION_ROW_KEYS,
    SCHEMA_V2,
    load_ledger_snapshot,
    parse_reviewed_contract_manifest,
    review_contract_targets,
    target_project_hash,
)
from business_api.reviewed_contract_source import source_digest
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_reviewed_contract_import_postgres import _seed_manifest, _state
from tests.test_reviewed_contract_import_postgres import reviewed_dsn as _reviewed_dsn
from tests.test_server_database_principal import _admin_dsn
from tests.test_server_database_principal import principal_dsn as _principal_dsn

postgres_dsn = _postgres_dsn
reviewed_dsn = _reviewed_dsn
principal_dsn = _principal_dsn
pytestmark = [pytest.mark.gate_c, pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)]


def _registration(dsn, monkeypatch, *, include_source_hold=False, include_source_alias=False, include_independent_scopes=False):
    old, _ = _seed_manifest(dsn, monkeypatch)
    row = old["rows"][0]
    selected = {key: row[key] for key in (
        "source_identity", "source_record", "project_id", "project_name", "project_revision",
        "vendor_id", "vendor_name", "vendor_revision", "currency")}
    selected.update(contract_amount=row["final_amount"], amount_field="Negotiated / Final Amount",
                    vendor_field="Awarded Bidder", allocations=[{
                        "cost_code": row["cost_code"], "cost_code_revision": row["cost_code_revision"],
                        "split_amount": row["final_amount"]}],
                    expected_target_ledger_hash=target_project_hash({"heads": [], "lines": [], "overrides": []}))
    selected_rows = [selected]
    if include_source_alias:
        selected["contract_amount"] = selected["allocations"][0]["split_amount"] = "14000.00"
        selected["source_record"]["fields"].update({"Negotiated / Final Amount": 14000,
            "Signed Contract Attachment": {"link": "https://drive.google.com/file/d/SignedContractFixture/view"}})
        alias = deepcopy(selected["source_record"])
        alias["record_id"] = "recAliasSameSignedContract"
        alias["fields"].update({"Bid Amount": 15500, "Contract": [{"file_token": "synthetic-upload"}],
                                "Proposals": [{"file_token": "synthetic-proposal"}]})
        selected["reviewed_source_alias_records"] = [alias]
    if include_source_hold:
        held = deepcopy(selected)
        held["source_identity"][-1] = "recReviewedSourceHold"
        held["source_record"]["record_id"] = "recReviewedSourceHold"
        held["review_source_reason"] = "source_change_order_parent_unconfirmed"
        selected_rows.append(held)
    if include_independent_scopes:
        selected["contract_amount"] = selected["allocations"][0]["split_amount"] = "14000.00"
        selected["source_record"]["fields"].update({"Negotiated / Final Amount": 14000,
            "SOW": "Framing Unit 1", "Signed Contract Attachment": {"link": "https://drive.google.com/file/d/SharedUnits/view"}})
        selected["reviewed_independent_scope"] = {"source_field": "SOW", "label": "Unit 1"}
        other = deepcopy(selected)
        other["source_identity"][-1] = other["source_record"]["record_id"] = "recIndependentUnit2"
        other["source_record"]["fields"]["SOW"] = "Framing Unit 2"
        other["reviewed_independent_scope"]["label"] = "Unit 2"
        selected_rows.append(other)
    source = {"calls": 0, "records": sorted([deepcopy(record) for row in selected_rows
        for record in [row["source_record"], *row.get("reviewed_source_alias_records", [])]], key=lambda record: record["record_id"])}

    async def capture(*, complete=False):
        assert complete is True
        source["calls"] += 1
        return deepcopy(source["records"]), {"provider_total": len(source["records"]), "awarded_count": len(source["records"])}

    monkeypatch.setattr("business_api.reviewed_contract_source._capture_current_source", capture)
    rows = parse_reviewed_contract_manifest({"schema": SCHEMA_V2,
        "source_snapshot_sha256": source_digest(source["records"]), "rows": selected_rows})
    return ParsedImportFile(import_type="contract_ledger", entity_type="contract_ledger",
                            source_kind="reviewed_lark_contracts", rows=rows), source


async def _apply(repository, parsed, **hooks):
    return await apply_reviewed_contract_import_as_database_principal(
        repository, parsed, impact=ImpactGraph().resolve("import", "contract_ledger"),
        operation_id="server-db-test-operation", diagnostics_id="server-db-test-diagnostics",
        idempotency_key="server-db-test-idempotency", server_run_id="server-db-test-run", **hooks)


def _project_only_binding_schema(dsn):
    # Reproduce the observed deployed constraint; do not widen its accepted
    # entity types or require write permission to this project-only table.
    with Connection.connect(_admin_dsn(dsn)) as admin:
        admin.execute("alter table business_api_entity_bindings "
                      "drop constraint business_api_entity_bindings_entity_type_check")
        admin.execute("alter table business_api_entity_bindings add constraint "
                      "business_api_entity_bindings_entity_type_check check(entity_type='project_master')")
        admin.execute("revoke insert,update on business_api_entity_bindings from costflow_business")


def test_database_import_has_truthful_audit_and_replays_committed_receipt(principal_dsn, monkeypatch):
    _project_only_binding_schema(principal_dsn)
    parsed, source = _registration(principal_dsn, monkeypatch, include_source_hold=True)

    async def scenario():
        repository = PostgresBusinessRepository(principal_dsn)
        finalized = []

        async def finalizer(cur, result):
            await cur.execute("select current_user as role, txid_current() as txid")
            actual = await cur.fetchone()
            assert actual["role"] == "costflow_business"
            assert result["database_authority"]["actor_kind"] == "postgres_role"
            finalized.append(actual["txid"])

        try:
            first = await _apply(repository, parsed, finalize_in_transaction=finalizer)
            before_replay = _state(principal_dsn)
            source["records"][0]["fields"]["Negotiated / Final Amount"] = 1
            second = await _apply(repository, parsed, finalize_in_transaction=finalizer)
            assert second == first and _state(principal_dsn) == before_replay
            assert len(finalized) == 2 and source["calls"] == 1
            return first
        finally:
            await repository._pool.close()

    receipt = _run_async(scenario())
    state = _state(principal_dsn)
    assert receipt["rows_imported"] == 1
    assert len(state["cloud_contract_ledger"]) == len(state["cloud_contract_ledger_lines"]) == 1
    assert not state["business_api_entity_bindings"]
    assert len(state["business_mutations"]) == 1
    assert len(state["business_compute_jobs"]) == 2
    audit, = state["business_mutations"]
    assert audit["user_id"] == "postgres-role:costflow_business"
    assert audit["actor_session_id"].startswith("postgres-backend:")
    assert audit["payload"]["database_authority"]["current_user"] == "costflow_business"
    assert audit["payload"]["reviewed_contract_result"] == receipt
    assert receipt["source_binding_mode"] == "contract_raw_and_mutation_audit"
    head, = state["cloud_contract_ledger"]
    raw = json.loads(head["raw_json"])
    row = parsed.rows[0]
    assert len(receipt["conflicts"]) == 1
    assert receipt["conflicts"][0]["source_record_id"] == "recReviewedSourceHold"
    assert receipt["conflicts"][0]["reason"] == "source_change_order_parent_unconfirmed"
    assert raw["source_identity"] == row["source_identity"]
    assert raw["source_record"] == row["source_record"]
    assert raw["source_provider_key"] == row["provider_key"]
    assert receipt["created_source_contracts"] == [{
        "source_record_id": row["source_identity"][4], "contract_id": head["id"],
        "provider_key": row["provider_key"], "source_record_sha256": row["source_record_sha256"]}]


def test_one_signed_contract_preserves_two_sources_without_double_amount_or_reimport(principal_dsn, monkeypatch):
    _project_only_binding_schema(principal_dsn)
    parsed, source = _registration(principal_dsn, monkeypatch, include_source_alias=True)

    async def scenario():
        repository = PostgresBusinessRepository(principal_dsn)
        try:
            receipt = await _apply(repository, parsed)
            after = _state(principal_dsn)
            assert await _apply(repository, parsed) == receipt
            assert _state(principal_dsn) == after and source["calls"] == 1
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    snapshot = await load_ledger_snapshot(cur, org_id="local")
                    original = parsed.rows[0]
                    alias_row = {key: deepcopy(original[key]) for key in REGISTRATION_ROW_KEYS}
                    alias = original["reviewed_source_alias_records"][0]
                    alias_row["source_record"] = alias
                    alias_row["source_identity"][-1] = alias["record_id"]
                    alias_row["expected_target_ledger_hash"] = target_project_hash(snapshot)
                    reparsed = parse_reviewed_contract_manifest({"schema": SCHEMA_V2,
                        "source_snapshot_sha256": original["source_snapshot_sha256"], "rows": [alias_row]})
                    review = await review_contract_targets(cur, reparsed, org_id="local")
                    assert review["new_count"] == 0 and review["already_present_count"] == 1
                    assert review["already_present"][0]["existing_contract_id"] == original["contract_id"]
            return receipt, after
        finally:
            await repository._pool.close()

    receipt, state = _run_async(scenario())
    assert receipt["rows_imported"] == 1 and receipt["source_records_covered"] == 2
    assert not state["business_api_entity_bindings"]
    head, = state["cloud_contract_ledger"]
    line, = state["cloud_contract_ledger_lines"]
    assert head["contract_amount"] == line["split_amount"] == 14000
    row = parsed.rows[0]
    raw = json.loads(head["raw_json"])
    assert raw["source_identity_aliases"] == row["source_identity_aliases"]
    assert raw["source_alias_records"] == row["reviewed_source_alias_records"]
    assert raw["source_alias_record_sha256"] == row["source_alias_record_sha256"]
    assert len(receipt["created_source_contracts"]) == 2
    assert {item["contract_id"] for item in receipt["created_source_contracts"]} == {head["id"]}
    assert {item["source_record_id"] for item in receipt["created_source_contracts"]} == {
        row["source_record"]["record_id"], row["reviewed_source_alias_records"][0]["record_id"]}
    audit, = state["business_mutations"]
    assert audit["payload"]["reviewed_contract_result"] == receipt
    assert len(state["business_compute_jobs"]) == 2


def test_independent_units_keep_source_final_scope_names_and_native_financial_grain(principal_dsn, monkeypatch):
    from costflow.services.contract_index import _dedup_ledger_contracts
    from costflow.services.contract_matching import LedgerContract

    _project_only_binding_schema(principal_dsn)
    parsed, _source = _registration(principal_dsn, monkeypatch, include_independent_scopes=True)

    async def scenario():
        repository = PostgresBusinessRepository(principal_dsn)
        try:
            return await _apply(repository, parsed)
        finally:
            await repository._pool.close()

    receipt = _run_async(scenario())
    state = _state(principal_dsn)
    assert receipt["rows_imported"] == receipt["source_records_covered"] == 2
    assert len(state["cloud_contract_ledger"]) == len(state["cloud_contract_ledger_lines"]) == 2
    assert not state["business_api_entity_bindings"]
    native = []
    for head in state["cloud_contract_ledger"]:
        raw = json.loads(head["raw_json"])
        assert head["contract_amount"] == 14000
        assert raw["reviewed_independent_scope"]["label"] in head["contract_name"]
        assert raw["reviewed_independent_scope"]["label"] in raw["source_record"]["fields"]["SOW"]
        line, = [line for line in state["cloud_contract_ledger_lines"] if line["contract_id"] == head["id"]]
        assert line["split_amount"] == 14000 and line["project_id"] == head["project_id"]
        native.append(LedgerContract(contract_id=head["id"], name=head["contract_name"], vendor=head["vendor_name"],
            project=head["project_id"], amount=head["contract_amount"], lines=[(line["scope_cost_code"], line["split_amount"])]))
    assert len(_dedup_ledger_contracts(native)) == 2
    assert sum(contract.amount for contract in _dedup_ledger_contracts(native)) == 28000


@pytest.mark.parametrize("stage", ["validate", "finalize"])
def test_database_import_hook_failure_rolls_back_all_business_state(principal_dsn, monkeypatch, stage):
    parsed, _ = _registration(principal_dsn, monkeypatch)
    before = _state(principal_dsn)

    async def scenario():
        repository = PostgresBusinessRepository(principal_dsn)

        async def fail(*_args):
            raise RuntimeError("synthetic_transaction_hook_failure")

        try:
            with pytest.raises(RuntimeError, match="synthetic_transaction_hook_failure"):
                await _apply(repository, parsed, **{stage + "_in_transaction": fail})
        finally:
            await repository._pool.close()

    _run_async(scenario())
    assert _state(principal_dsn) == before
