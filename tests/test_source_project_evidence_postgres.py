"""Unchanged original inputs re-recognized through the normal durable job chain."""
import json
from copy import deepcopy

import pytest

from business_api.compute_projection_jobs import run_compute_projection_jobs
from business_api.file_imports import _apply_rows
from business_api.models import ComputeJobStartRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_rollup_jobs import (
    compute_project_financial_facts,
    load_project_financial_inputs,
)
from costflow.schema import record_id_for_key
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_source_contract_import import manifest, parse
from tests.test_source_flow_evidence import payment_source

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_same_source_hash_old_project_result_is_replaced_by_normal_jobs(postgres_dsn, monkeypatch):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "eager")
    user = UserContext(user_id="project-rule-test", role="super_admin")
    source = payment_source()
    fields = source["raw_json"]["_original_form"]["record"]["fields"]
    fields.update({
        "Payment Details (Project Expense - Hard Cost)-Project":
            "123 Maple Ave || New Construction|123 Maple Ave || New Construction",
        "Payment Details (Project Expense - Hard Cost)-Amount": "31.17|68.83",
        "Payment Details (Project Expense - Hard Cost)-Cost Code": "06-11-0030|06-11-0030",
        "Payment Details (Project Expense - Hard Cost)-Reason for payment": "First work|Second work",
    })
    data = manifest()
    data["capture"]["records"][0]["fields"].update(project="123 Maple Avenue", vendor="Contract Supplier")

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repo._pool.connection() as connection:
                async with connection.cursor() as cur:
                    await cur.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name) "
                                      "values('local','PROJECT-A','PROJECT-A','123 Maple Avenue')")
                    await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) "
                                      "values('local','V1','Contract Supplier')")
                    await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) "
                                      "values('local','06-11-0030','Framing',3)")
                    await cur.execute("insert into source_transactions(record_key,source_key,source_record_id,request_no,"
                                      "amount,payee,flow_type,status,raw_json) values(%s,%s,%s,%s,%s,%s,'Payment','Completed',%s::jsonb)",
                                      tuple(source[key] for key in ("record_key", "source_key", "source_record_id", "request_no", "amount", "payee"))
                                      + (json.dumps(source["raw_json"]),))
                    await _apply_rows(cur, parse(data), user=user, changed_master_rows=[])
                    await cur.execute('insert into cell_state(record_id,"column",value,is_user_modified,updated_at) '
                                      "values(%s,'include_in_dynamic','yes',1,0)",
                                      (record_id_for_key(source["record_key"]),))
                    await cur.execute("select to_jsonb(s) as value from source_transactions s order by record_key")
                    original = await cur.fetchall()
                    await cur.execute("select to_jsonb(s) as value from cell_state s order by record_id")
                    manual_before = await cur.fetchall()

            async def chain(operation):
                for kind in ("fingerprint_source_rows", "rebuild_split_rows", "rebuild_vendor_resolution",
                             "recalculate_supplier_rollups", "recalculate_contract_rollups", "recalculate_project_rollups"):
                    queued = await repo.queue_compute_job(ComputeJobStartRequest(job_type=kind,
                        project_ids=["PROJECT-A"] if kind in {"recalculate_contract_rollups", "recalculate_project_rollups"} else [],
                        source_key="payment_lark" if kind in {"fingerprint_source_rows", "rebuild_split_rows"} else "",
                        idempotency_key=operation + ":" + kind), user=user, operation_id=operation, diagnostics_id=operation)
                    async with repo._pool.connection() as connection:
                        done = await run_compute_projection_jobs(connection, target_job_ids=(queued.job_id,), max_jobs=1)
                    assert done.completed == 1 and not done.failed, done.model_dump_json()

            async def leaves():
                async with repo._pool.connection() as connection:
                    async with connection.cursor() as cur:
                        await cur.execute("select row_id,recognized_project_id,split_amount,contract_allocation from "
                                          "business_flow_projection_leaf_rows where is_leaf order by sort_order,row_id")
                        return await cur.fetchall()

            # Establish the old wrong result through the real writer/job path,
            # not by manually fabricating or changing a projected row.
            with monkeypatch.context() as previous:
                previous.setattr("costflow.services.source_flow_details.project_label_positions",
                                 lambda value, _resolver, _count: str(value or "").split("|"))
                await chain("project-rule-old")
            old = await leaves()
            assert old and all(not row["recognized_project_id"] for row in old)
            await chain("project-rule-new")
            current = await leaves()
            assert len(current) == 2
            assert [float(row["split_amount"]) for row in current] == [31.17, 68.83]
            assert all(row["recognized_project_id"] == "PROJECT-A" for row in current)
            await chain("project-rule-repeat")
            assert await leaves() == current
            async with repo._pool.connection() as connection:
                async with connection.cursor() as cur:
                    await cur.execute("select to_jsonb(s) as value from source_transactions s order by record_key")
                    assert await cur.fetchall() == original
                    await cur.execute("select status from business_compute_jobs")
                    assert all(row["status"] == "succeeded" for row in await cur.fetchall())
                    await cur.execute("select to_jsonb(s) as value from cell_state s order by record_id")
                    assert await cur.fetchall() == manual_before
                    inputs = await load_project_financial_inputs(cur, ("PROJECT-A",))
                    facts = compute_project_financial_facts(inputs)[0]["PROJECT-A"]
                    assert facts.paid == 100 and facts.incurred == 100
        finally:
            await repo._pool.close()

    before = deepcopy(source)
    _run_async(scenario())
    assert source == before
