"""Real database-login import, atomic failure and receipt recovery."""
from __future__ import annotations

from copy import deepcopy

import pytest

from business_api.file_imports import (
    ParsedImportFile,
    apply_reviewed_contract_import_as_database_principal,
)
from business_api.impact import ImpactGraph
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.reviewed_contract_import import (
    SCHEMA_V2,
    parse_reviewed_contract_manifest,
    target_project_hash,
)
from business_api.reviewed_contract_source import source_digest
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_reviewed_contract_import_postgres import _seed_manifest, _state
from tests.test_reviewed_contract_import_postgres import reviewed_dsn as _reviewed_dsn
from tests.test_server_database_principal import principal_dsn as _principal_dsn

postgres_dsn = _postgres_dsn
reviewed_dsn = _reviewed_dsn
principal_dsn = _principal_dsn
pytestmark = [pytest.mark.gate_c, pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)]


def _registration(dsn, monkeypatch):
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
    source = {"calls": 0, "records": [deepcopy(selected["source_record"])]}

    async def capture(*, complete=False):
        assert complete is True
        source["calls"] += 1
        return deepcopy(source["records"]), {"provider_total": 1, "awarded_count": 1}

    monkeypatch.setattr("business_api.reviewed_contract_source._capture_current_source", capture)
    rows = parse_reviewed_contract_manifest({"schema": SCHEMA_V2,
        "source_snapshot_sha256": source_digest(source["records"]), "rows": [selected]})
    return ParsedImportFile(import_type="contract_ledger", entity_type="contract_ledger",
                            source_kind="reviewed_lark_contracts", rows=rows), source


async def _apply(repository, parsed, **hooks):
    return await apply_reviewed_contract_import_as_database_principal(
        repository, parsed, impact=ImpactGraph().resolve("import", "contract_ledger"),
        operation_id="server-db-test-operation", diagnostics_id="server-db-test-diagnostics",
        idempotency_key="server-db-test-idempotency", server_run_id="server-db-test-run", **hooks)


def test_database_import_has_truthful_audit_and_replays_committed_receipt(principal_dsn, monkeypatch):
    parsed, source = _registration(principal_dsn, monkeypatch)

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
    assert len(state["business_api_entity_bindings"]) == len(state["business_mutations"]) == 1
    assert len(state["business_compute_jobs"]) == 2
    audit, = state["business_mutations"]
    assert audit["user_id"] == "postgres-role:costflow_business"
    assert audit["actor_session_id"].startswith("postgres-backend:")
    assert audit["payload"]["database_authority"]["current_user"] == "costflow_business"
    assert audit["payload"]["reviewed_contract_result"] == receipt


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
