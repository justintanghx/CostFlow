"""Actual eager publication and independent native consumers of contract shares."""

import asyncio
import json
import uuid

import pytest

from business_api.compute_projection_jobs import run_compute_projection_jobs
from business_api.models import ComputeJobStartRequest, UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.source_identity import record_id_for_key
from costflow.services.project_fact_views import build_project_view_native
from costflow.services.project_facts import _unpack_project_scope, project_facts_content_hash
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_source_contract_financial_allocations import CODE, allocation_inputs
from tests.test_source_contract_financial_allocations_postgres import seed

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize(("manual_choice", "original_source"), [(False, True), (True, False), (False, False)],
                         ids=["automatic-source", "explicit-manual", "protected-unmapped"])
def test_eager_multi_contract_publication_reaches_two_native_clients(
    postgres_dsn, monkeypatch, manual_choice, original_source
):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "eager")
    inputs, leaf = allocation_inputs()
    allocation = {"allocations": leaf["contract_allocations_json"]} if manual_choice else {}
    expected_paid = [30, 120] if manual_choice else [50, 100]
    expected_incurred = 220 if manual_choice else 200

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    await seed(cur, inputs.contract_rows, project="project-1", code=CODE,
                               vendor="supplier-1", amount=150, original_source=original_source)
                    await cur.execute("update cloud_project_master set project_name='project-1',revision=revision+1 "
                                      "where project_id='project-1'")
                    if not original_source:
                        record_id = record_id_for_key("retained-manual-source")
                        await cur.execute("update business_flow_projection_leaf_rows set record_id=%s,contract_allocation=%s::jsonb",
                                          (record_id, json.dumps(allocation)))
                        await cur.execute("update business_vendor_resolution_rows set record_id=%s", (record_id,))
                        await cur.execute("""insert into split_rows(org_id,row_id,record_id,record_key,level,sort_order,
                            split_amount,is_user_modified,recognized_project_id,recognized_project_state,
                            recognized_project_name,recognized_cost_code,recognized_cost_code_state,raw_json,revision)
                            values('local','manual-leaf',%s,'retained-manual-source',3,1,150,1,
                            'project-1','user','project-1',%s,'user',%s,1)""",
                            (record_id, CODE, json.dumps({"contract_allocation": allocation})))
                    if manual_choice:
                        await cur.execute("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json,raw_json) "
                                          "values('local','manual-leaf',%s,'{}')", (leaf["contract_ids_json"],))
                    await cur.execute("select to_jsonb(source) as value from source_transactions source order by record_key")
                    before_source = await cur.fetchall()
                    await cur.execute("select to_jsonb(manual) as value from split_rows manual order by row_id")
                    before_manual = await cur.fetchall()
                    await cur.execute("select to_jsonb(choice) as value from cloud_contract_row_overrides choice order by row_id")
                    before_choices = await cur.fetchall()
            operation = "eager-contract-shares:" + uuid.uuid4().hex
            for kind in ("fingerprint_source_rows", "rebuild_split_rows", "rebuild_vendor_resolution",
                         "recalculate_supplier_rollups", "recalculate_contract_rollups", "recalculate_project_rollups"):
                queued = await repository.queue_compute_job(ComputeJobStartRequest(job_type=kind,
                    project_ids=["project-1"] if kind in {"recalculate_contract_rollups", "recalculate_project_rollups"} else [],
                    source_key="ramp" if kind in {"fingerprint_source_rows", "rebuild_split_rows"} else "",
                    idempotency_key=operation + ":" + kind),
                    user=UserContext(user_id="test", role="super_admin"), operation_id=operation, diagnostics_id=operation)
                async with repository._pool.connection() as connection:
                    done = await run_compute_projection_jobs(connection, target_job_ids=(queued.job_id,), max_jobs=1)
                assert done.completed == 1, done.model_dump_json()

            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    await cur.execute("select row_id,split_amount,is_user_modified,warning_flags,contract_allocation,"
                                      "recognized_project_id,recognized_project_name,recognized_project_state,"
                                      "recognized_cost_code,recognized_cost_code_state "
                                      "from business_flow_projection_leaf_rows where is_leaf order by row_id")
                    leaves = await cur.fetchall()
                    assert sum(row["split_amount"] for row in leaves) == 150
                    if original_source:
                        assert sorted(row["split_amount"] for row in leaves) == [50, 100]
                        assert all(not row["is_user_modified"] for row in leaves)
                        assert {row["contract_allocation"]["contract_id"] for row in leaves} == {
                            row["contract_id"] for row in inputs.contract_rows}
                        assert all(row["contract_allocation"]["source_item_id"] == "ramp:allocation-payment:0"
                                   and not row["contract_allocation"]["assumed_average"] for row in leaves)
                        await cur.execute("select count(*) as count from split_rows")
                        assert (await cur.fetchone())["count"] == 0
                    elif not manual_choice:
                        assert len(leaves) == 1 and leaves[0]["row_id"] == "manual-leaf"
                        assert leaves[0]["is_user_modified"] and not leaves[0]["contract_allocation"]
                        assert "manual_source_item_mapping_required" in leaves[0]["warning_flags"]
                        assert tuple(leaves[0][key] for key in (
                            "recognized_project_id", "recognized_project_name", "recognized_project_state",
                            "recognized_cost_code", "recognized_cost_code_state")) == (
                                "project-1", "project-1", "user", CODE, "user")
                        # Manual fields remain authoritative, but their current
                        # project/supplier/code can still attribute the expense.
                        await cur.execute("select row_id,project_id,contract_ids_json,allocations_json "
                                          "from business_contract_attribution_rows order by row_id")
                        attributions = await cur.fetchall()
                        assert len(attributions) == 1
                        attribution = attributions[0]
                        assert (attribution["row_id"], attribution["project_id"]) == ("manual-leaf", "project-1")
                        assert sorted(json.loads(attribution["contract_ids_json"])) == sorted(
                            row["contract_id"] for row in inputs.contract_rows)
                        allocations = json.loads(attribution["allocations_json"])
                        expected_allocations = [{**item, "amount_minor": share,
                            "basis": "remaining_contract_amount:exact_cost_code", "assumed_average": False}
                            for item, share in zip(sorted(leaf["contract_allocations_json"], key=lambda a: a["contract_id"]),
                                                   (10000, 5000), strict=True)]
                        assert sorted(allocations, key=lambda item: item["contract_id"]) == sorted(
                            expected_allocations, key=lambda item: item["contract_id"])
                        assert sum(item["amount_minor"] for item in allocations) == 15000
                    await cur.execute("select to_jsonb(source) as value from source_transactions source order by record_key")
                    assert await cur.fetchall() == before_source
                    await cur.execute("select to_jsonb(manual) as value from split_rows manual order by row_id")
                    assert await cur.fetchall() == before_manual
                    await cur.execute("select to_jsonb(choice) as value from cloud_contract_row_overrides choice order by row_id")
                    assert await cur.fetchall() == before_choices

            def client():
                provider = PostgresReadModelProvider(postgres_dsn)
                try:
                    packet, digest, revision, _ = provider.project_runtime_snapshot(
                        project_id="project-1", view_key="project_facts", metadata_only=False)
                    assert project_facts_content_hash(packet) == digest
                    scope = _unpack_project_scope(packet, "project-1")
                    assert sorted(item["paid"] for item in scope["contract_displays"][CODE]["entries"]) == expected_paid
                    assert all("physical_lines" not in row and "contract_raw_json" not in row
                               for row in packet["scope"]["contract_rows"])
                    views = {view: build_project_view_native(packet, view, expected_hash=digest,
                        expected_org_id="local", expected_project_id="project-1") for view in
                        ("cost_code", "fee_category", "supplier", "payment", "cost_summary_detail")}
                    assert views["cost_summary_detail"]["rows"][0]["values"]["csd_cost"] == expected_incurred
                    return packet, digest, revision, views
                finally:
                    provider.close()

            first, second = await asyncio.to_thread(client), await asyncio.to_thread(client)
            assert first == second
        finally:
            await repository._pool.close()

    _run_async(scenario())
