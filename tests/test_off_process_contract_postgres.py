"""An off-process assignment is scoped, persistent and personally reversible."""

import asyncio
import json

import pytest

from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.repository import MutationRejected, RevisionConflict
from business_api.runtime_snapshots import normalize_runtime_snapshot
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_contract_edit_history_postgres import _fixture
from tests.test_edit_history_postgres import _move
from tests.test_master_edit_history_postgres import _commit

postgres_dsn = _postgres_dsn


def test_off_process_contract_assignment_history_and_scope(postgres_dsn):
    _run_async(_scenario(postgres_dsn))


async def _scenario(dsn):
    repository, user = await _fixture(dsn)
    provider = PostgresReadModelProvider(dsn)
    try:
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                # Header belongs elsewhere; the applicable child line owns project/code.
                await cur.execute("update cloud_contract_ledger set project_id='project-2',revision=revision+1 where id='contract-1'")
                await cur.execute("update cloud_contract_ledger_lines set scope_cost_code='01-11-0000',revision=revision+1 where id='line-1'")
        fields = {"project_id": "project-1", "project_name": "History project", "cost_code": "01-11-0010",
                  "amount": "150", "payee": "Recipient", "cost_item": "Payment", "cost_desc": "original ledger detail"}
        await _commit(repository, user, "off_process_cost", "assigned-cost", payload=fields)
        assignment = {"project_id": "project-1", "field_key": "contract_ids", "new_value": "contract-1"}
        await _commit(repository, user, "off_process_cost", "assigned-cost", revision=1, payload=assignment)
        rows = (await asyncio.to_thread(provider.off_process_costs))["rows"]
        assert rows[0]["contract_ids"] == ["contract-1"]
        history = await repository.edit_history(user=user)
        action = history["undo"][0]
        assert "C001" in action["description"]["zh"]
        assert "raw_json" not in action["description"]["zh"]
        await _move(repository, user, direction="undo", target=action["action_id"], revision=history["revision"])
        assert (await asyncio.to_thread(provider.off_process_costs))["rows"][0]["contract_ids"] == []
        history = await repository.edit_history(user=user)
        await _move(repository, user, direction="redo", target=action["action_id"], revision=history["revision"])
        row = (await asyncio.to_thread(provider.off_process_costs))["rows"][0]
        assert row["contract_ids"] == ["contract-1"]
        with pytest.raises(RevisionConflict):
            await _commit(repository, user, "off_process_cost", "assigned-cost", revision=1, payload=assignment)
        for field, value in (("project_id", "project-2"), ("cost_code", "26-01-0010"), ("contract_ids", "missing")):
            with pytest.raises(MutationRejected):
                await _commit(repository, user, "off_process_cost", "assigned-cost", revision=row["revision"],
                              payload={"project_id": "project-1", "field_key": field, "new_value": value})
        # A subsequent full-row save does not erase the new relation/source fields.
        await _commit(repository, user, "off_process_cost", "assigned-cost", revision=row["revision"],
                      payload={**fields, "amount": "175"})
        row = (await asyncio.to_thread(provider.off_process_costs))["rows"][0]
        assert row["contract_ids"] == ["contract-1"] and row["cost_desc"] == fields["cost_desc"]
        raw = json.loads(row["raw_json"]) if isinstance(row["raw_json"], str) else row["raw_json"]
        assert raw["contract_ids"] == ["contract-1"]
        from business_api.contract_candidates import contract_candidate_catalog

        catalog = contract_candidate_catalog(await asyncio.to_thread(provider.contract_ledger, project_ids=("project-1",)))
        snapshot = normalize_runtime_snapshot("off_process_cost", {"rows": [row], "source_complete": True},
                                              candidate_sources={"contract_ledger": catalog})
        result = snapshot["rows"][0]
        descriptor = result["field_mutations"]["op_attributed_contract"]
        assert descriptor["payload"]["field_key"] == "contract_ids"
        assert descriptor["expected_revision"] == row["revision"]
        assert "Demolition" in result["values"]["op_attributed_contract"]
        assert [option["value"] for option in snapshot["candidate_sources"][descriptor["options_source"]]["options"]] == ["contract-1"]
        await _commit(repository, user, "off_process_cost", "assigned-cost", revision=row["revision"],
                      payload={**assignment, "new_value": ""})
        assert (await asyncio.to_thread(provider.off_process_costs))["rows"][0]["contract_ids"] == []
    finally:
        provider.close()
        await repository._pool.close()
