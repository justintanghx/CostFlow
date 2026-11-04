"""Normal claim/handler/completion chain, including a compensating generation."""
import asyncio
import gzip
import json
from copy import deepcopy
from decimal import Decimal

import pytest
from test_automatic_projection_repair import (  # noqa: F401
    _run_async,
    fixture_scope,
    postgres_dsn,
    previous_algorithm,
    worker,
)
from test_automatic_projection_repair import (
    repair_dsn as _repair_dsn,
)

from business_api.automatic_projection_repair import (
    commit_repair,
    digest,
    read_preview,
    request_scope,
)

repair_dsn = _repair_dsn


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_forward_and_compensation_complete_all_normal_jobs(repair_dsn, monkeypatch, request):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "eager")
    async def scenario():
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        from business_api.compute_projection_jobs import (
            PERSISTED_OUTPUT_HANDLERS,
            run_compute_projection_jobs,
        )
        from business_api.file_imports import _queue_jobs
        from business_api.impact import ImpactGraph
        from costflow.services.project_facts import decode_project_facts

        handlers = dict(PERSISTED_OUTPUT_HANDLERS)
        handlers["rebuild_split_rows"] = worker().rebuild_flow_projection

        async def finish(connection, receipt):
            job_ids = [j["job_id"] for j in receipt["queued_jobs"]]
            assert len(job_ids) == len(set(job_ids)) == 4
            pending = list(job_ids)
            rounds = []
            for _ in range(8):
                result = await run_compute_projection_jobs(connection, max_jobs=len(pending),
                    worker_id="isolated-controlled-repair", handlers=handlers, target_job_ids=pending)
                assert result.failed == 0, result.model_dump()
                await connection.commit()
                async with connection.cursor() as cur:
                    await cur.execute("select job_id,job_type,status,output_revision from business_compute_jobs where operation_id=%s",
                        (receipt["operation_id"],))
                    states = [dict(r) for r in await cur.fetchall()]
                await connection.commit()
                assert len(states) == 4 and {r["job_id"] for r in states} == set(job_ids)
                assert {r["job_type"] for r in states} == {"rebuild_split_rows", "rebuild_vendor_resolution",
                    "recalculate_supplier_rollups", "recalculate_project_rollups"}
                assert {r["status"] for r in states} <= {"queued", "succeeded"}, states
                rounds.append({"attempted": result.attempted, "completed": result.completed,
                    "statuses": {r["job_type"]: r["status"] for r in states}})
                if all(r["status"] == "succeeded" for r in states):
                    assert all(r["output_revision"] > 0 for r in states)
                    return states
                completed_ids = {r["job_id"] for r in states if r["status"] == "succeeded"}
                pending = [job_id for job_id in job_ids if job_id not in completed_ids]
                await asyncio.sleep(0.25)
            pytest.fail(f"exact repair chain did not reach all four terminal outputs: {rounds!r}; {states!r}")

        async def business(cur, expected_facts_count, job_states):
            revisions = {row["job_type"]: row["output_revision"] for row in job_states}
            await cur.execute("select head.revision,head.manifest,snapshot.content_hash,snapshot.payload_gzip "
                "from business_project_analysis_heads head join business_project_runtime_snapshots snapshot "
                "on snapshot.org_id=head.org_id and snapshot.project_id=head.project_id and snapshot.revision=head.revision "
                "and snapshot.content_hash=head.manifest#>>'{facts,content_hash}' and snapshot.view_key='project_facts' "
                "where head.org_id='local' and head.project_id='project-1'")
            head = dict(await cur.fetchone())
            facts, _, _ = decode_project_facts(gzip.decompress(bytes(head["payload_gzip"])),
                expected_hash=head["content_hash"], expected_org_id="local", expected_project_id="project-1")
            assert str(head["revision"]) == str(facts["revision"])
            assert head["revision"] == revisions["recalculate_project_rollups"]
            assert facts["component_revisions"]["flow"] == revisions["rebuild_split_rows"]
            assert facts["component_revisions"]["project_rollup"] == revisions["recalculate_project_rollups"]
            assert len(facts["leaves"]) == head["manifest"]["facts"]["row_count"] == expected_facts_count > 0
            assert sum(Decimal(str(row["split_amount"])) for row in facts["leaves"]) == Decimal("100")
            assert {row["recognized_project_id"] for row in facts["leaves"]} == {"project-1"}
            financial = facts["scope"]["project_financial_rows"]
            assert len(financial) == 1 and financial[0]["project_id"] == "project-1"
            assert financial[0]["values"]["financial_output_revision"] == revisions["recalculate_project_rollups"]
            values = {key: value for key, value in financial[0]["values"].items() if not key.endswith("_revision")}
            assert Decimal(str(values["summary_incurred_cost"])) == Decimal("100")
            assert Decimal(str(values["summary_dynamic_cost"])) == Decimal("100")
            assert Decimal(str(values["summary_paid_amount"])) == Decimal("100")
            await cur.execute("select project_id,group_key,section,vendor_id,vendor_number,vendor_name,vendor_scope_of_work,"
                "is_master,is_unmatched,flow_count,split_amount,output_revision,vendor_resolution_revision,leaf_output_revision "
                "from business_supplier_rollup_rows "
                "where project_id='project-1' order by group_key")
            supplier = [dict(row) for row in await cur.fetchall()]
            assert len(supplier) == 1
            assert supplier[0]["group_key"] == "empty:" and supplier[0]["vendor_id"] == ""
            assert supplier[0]["is_unmatched"] and not supplier[0]["is_master"]
            assert supplier[0]["flow_count"] == expected_facts_count and supplier[0]["split_amount"] == Decimal("100")
            assert supplier[0].pop("output_revision") == revisions["recalculate_supplier_rollups"]
            assert supplier[0].pop("vendor_resolution_revision") == revisions["rebuild_vendor_resolution"]
            assert supplier[0].pop("leaf_output_revision") == revisions["rebuild_split_rows"]
            await cur.execute("select recognized_project_id,sum(split_amount) amount "
                "from business_flow_projection_leaf_rows where is_leaf group by recognized_project_id")
            assert {row["recognized_project_id"]: row["amount"] for row in await cur.fetchall()} == {
                "project-1": Decimal("100"), "": Decimal("100")}
            await cur.execute("select * from source_transactions order by source_key,record_key")
            sources = [dict(row) for row in await cur.fetchall()]
            assert [(row["source_key"], row["record_key"]) for row in sources] == [
                ("speed_lark", "speed_lark:request:fixture-unmatched"), ("speed_lark", "speed_lark:request:fixture-valid")]
            assert {(row["revision"], row["amount"], row["flow_type"], row["status"]) for row in sources} == {
                (7, "100", "Speed Lark", "Under Review")}
            return {"facts": facts, "financial": values, "supplier": supplier, "revision": head["revision"], "sources": sources}

        async def refresh_before(cur, scope):
            for entry in scope["records"]:
                await cur.execute("select * from business_flow_projection_leaf_rows where record_key=%s order by sort_order,row_id",
                    (entry["record_key"],))
                stored = [dict(row, has_manual_contract_override=False, has_contract_override=False) for row in await cur.fetchall()]
                entry["before_rows"] = {row["row_id"]: digest(row) for row in stored}

        async with await AsyncConnection.connect(repair_dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                scope = await fixture_scope(cur)
                baseline_request = request_scope({"scope": scope, "write_project_ids": ["project-1"], "comparison_project_ids": []})
                impact = ImpactGraph().resolve("update", "split_row")
                await cur.execute("""insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,
                    entity_key,idempotency_key,operation,entity_type,entity_id,base_revision,revision,payload,impact)
                    values('fixture-baseline','fixture-baseline','fixture-baseline','system:controlled-maintenance',
                    'fixture-baseline','fixture-baseline','fixture_baseline','split_row','fixture',0,7,'{}'::jsonb,%s::jsonb)""",
                    (json.dumps(impact.model_dump()),))
                baseline_jobs = await _queue_jobs(cur, impact, audit_id="fixture-baseline", operation_id="fixture-baseline",
                    diagnostics_id="fixture-baseline", source_detail="isolated nonzero baseline", rows_imported=0,
                    rows_skipped=0, project_ids=["project-1"], request_scope=baseline_request)
                baseline = {"operation_id": "fixture-baseline", "queued_jobs": [job.model_dump(mode="json") for job in baseline_jobs]}
            await conn.commit()
            with previous_algorithm():
                baseline_states = await finish(conn, baseline)
            async with conn.cursor() as cur:
                before_business = await business(cur, 2, baseline_states)
                await refresh_before(cur, scope)
                manifest = await read_preview(cur, scope)
                await conn.commit()
                receipt = await commit_repair(cur, manifest)
                await conn.commit()
            forward_states = await finish(conn, receipt)
            async with conn.cursor() as cur:
                forward_business = await business(cur, 1, forward_states)
                assert forward_business["financial"] == before_business["financial"]
                assert forward_business["sources"] == before_business["sources"]
                replay = await commit_repair(cur, manifest)
                assert replay["completion_verified"] is False  # client acceptance is separate
                assert {r["status"] for r in replay["observed_job_states"]} == {"succeeded"}
                inverse_scope = deepcopy(scope)
                inverse_scope["compensates_operation_id"] = receipt["operation_id"]
                for entry, original in zip(inverse_scope["records"], manifest["outputs"], strict=True):
                    await cur.execute("select * from business_flow_projection_leaf_rows where record_key=%s order by sort_order,row_id", (entry["record_key"],))
                    current = [dict(r, has_manual_contract_override=False, has_contract_override=False) for r in await cur.fetchall()]
                    entry["before_rows"] = {r["row_id"]: digest(r) for r in current}
                    leaves = [r for r in original["before"] if r["is_leaf"]]
                    entry["expected_leaf_count"] = len(leaves)
                    entry["expected_leaf_slots"] = [[r["recognized_cost_code"], r["split_amount"]] for r in leaves]
                with previous_algorithm():
                    inverse = await read_preview(cur, inverse_scope)
                    compensation = await commit_repair(cur, inverse)
                    await conn.commit()
            # No normal executor runs in this isolated process/database. The
            # production runbook requires a verified pause before this binding.
            with previous_algorithm():
                reversed_states = await finish(conn, compensation)
            for job_type in {r["job_type"] for r in baseline_states}:
                assert {r["job_type"]: r["output_revision"] for r in reversed_states}[job_type] > {
                    r["job_type"]: r["output_revision"] for r in forward_states}[job_type] > {
                    r["job_type"]: r["output_revision"] for r in baseline_states}[job_type]
            async with conn.cursor() as cur:
                restored_business = await business(cur, 2, reversed_states)
                assert restored_business["financial"] == before_business["financial"]
                assert restored_business["supplier"] == before_business["supplier"]
                assert restored_business["sources"] == before_business["sources"]
                fact_fields = ("row_id", "split_amount", "recognized_project_id", "recognized_cost_code")
                def semantics(facts):
                    return {row["row_id"]: {key: row[key] for key in fact_fields} for row in facts["leaves"]}
                assert semantics(restored_business["facts"]) == semantics(before_business["facts"])
                assert restored_business["facts"]["source_records"] == before_business["facts"]["source_records"]
                assert restored_business["revision"] > forward_business["revision"] > before_business["revision"]
                evidence = {name: {"canonical_leaf_count": len(state["facts"]["leaves"]),
                    "canonical_amount": str(sum(Decimal(str(row["split_amount"])) for row in state["facts"]["leaves"])),
                    "financial": state["financial"], "supplier": state["supplier"],
                    "source_count": len(state["sources"]), "publication_revision": state["revision"]}
                    for name, state in (("before", before_business), ("forward", forward_business), ("restored", restored_business))}
                request.node.user_properties.append(("nonzero_financial_roundtrip", json.dumps(evidence, sort_keys=True, default=str)))
                await cur.execute("select count(*) as n from split_rows")
                assert (await cur.fetchone())["n"] == 0
                await cur.execute("select count(*) as n from business_flow_projection_leaf_rows where is_leaf")
                assert (await cur.fetchone())["n"] == 6
                await cur.execute("select source_key,record_key,revision,amount from source_transactions order by record_key")
                assert {(r["revision"], r["amount"]) for r in await cur.fetchall()} == {(7, "100")}
    _run_async(scenario())
