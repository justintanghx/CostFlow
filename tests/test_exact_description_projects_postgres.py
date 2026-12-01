"""Real durable publication of exact descriptions without changing original inputs."""
import json

import pytest

from business_api.compute_projection_jobs import run_compute_projection_jobs
from business_api.models import ComputeJobStartRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_grouping import project_group_sql
from costflow.constants import EMPTY_PROJECT_BUCKET_ID
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_source_flow_evidence import payment_source

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_exact_descriptions_and_global_labels_publish_without_guessing(postgres_dsn, monkeypatch):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "eager")
    user = UserContext(user_id="exact-description-test", role="super_admin")

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repo._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name) "
                                   "values('local','A','A','1151 Hazel Avenue'),('local','ALL','ALL','All projects')")
                for name, label, work in (
                    ("exact", "Multiple Projects", "1151 Hazel|1151 Hazel"),
                    ("mixed", "Multiple Projects", "1151 Hazel|Andres"),
                    ("raw", "Multiple Projects", "Work at 1035 Walsh Ave|Paint at 1035 Walsh Avenue"),
                    ("literal", "All Projects", "First work|Second work"),
                    ("nonliteral", "All Day Inspections", "First work|Second work"),
                ):
                    source = payment_source()
                    source.update(record_key="payment_lark:" + name, source_record_id=name, request_no=name)
                    packet = source["raw_json"]["_original_form"]
                    packet["source_identity"] = ["payment_lark", name]
                    packet["record"]["fields"]["Request No."] = name
                    packet["index"]["request_no"] = name
                    packet["supplier_evidence"]["request_no"] = name
                    packet["record"]["fields"].update({
                        "Payment Details (Project Expense - Hard Cost)-Project": label,
                        "Payment Details (Project Expense - Hard Cost)-Amount": "31.17|68.83",
                        "Payment Details (Project Expense - Hard Cost)-Cost Code": "06-11-0030|06-11-0030",
                        "Payment Details (Project Expense - Hard Cost)-Reason for payment": work,
                    })
                    await conn.execute("insert into source_transactions(record_key,source_key,source_record_id,request_no,"
                        "amount,payee,flow_type,status,raw_json) values(%s,%s,%s,%s,%s,%s,'Payment','Completed',%s::jsonb)",
                        tuple(source[key] for key in ("record_key", "source_key", "source_record_id", "request_no", "amount", "payee"))
                        + (json.dumps(source["raw_json"]),))
                async with conn.cursor() as cur:
                    await cur.execute("select to_jsonb(s) as value from source_transactions s order by record_key")
                    original = await cur.fetchall()
            previous = None
            for pass_number in range(2):
                for kind in ("fingerprint_source_rows", "rebuild_split_rows"):
                    operation = f"exact-description-{pass_number}-{kind}"
                    job = await repo.queue_compute_job(ComputeJobStartRequest(job_type=kind,
                        source_key="payment_lark", idempotency_key=operation), user=user,
                        operation_id=operation, diagnostics_id=operation)
                    async with repo._pool.connection() as conn:
                        done = await run_compute_projection_jobs(conn, target_job_ids=(job.job_id,), max_jobs=1)
                    assert done.completed == 1 and not done.failed, done.model_dump_json()
                async with repo._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute("select record_key,recognized_project_id,recognized_project_state,recognized_project_name,project_name,"
                                          "split_amount,contract_allocation,warning_flags,"
                                          f"{project_group_sql()} as project_group "
                                          "from business_flow_projection_leaf_rows leaf where is_leaf "
                                          "order by record_key,sort_order,row_id")
                        leaves = await cur.fetchall()
                        grouped = {name: [row for row in leaves if row["record_key"] == "payment_lark:" + name]
                                   for name in ("exact", "mixed", "raw", "literal", "nonliteral")}
                        for name, project in (("exact", "A"), ("literal", "ALL")):
                            assert [float(row["split_amount"]) for row in grouped[name]] == [31.17, 68.83], grouped
                            assert all(row["recognized_project_id"] == project for row in grouped[name])
                        raw = grouped["raw"]
                        assert [float(r["split_amount"]) for r in raw] == [31.17, 68.83]
                        assert all(r["recognized_project_name"] == r["project_name"] == "1035 Walsh Ave" for r in raw)
                        assert all(r["project_group"] == r["contract_allocation"]["project_id"] == "raw:1035 Walsh Ave" for r in raw)
                        mixed = grouped["mixed"]
                        assert [float(row["split_amount"]) for row in mixed] == [31.17, 68.83]
                        assert mixed[0]["recognized_project_id"] == "A"
                        assert not mixed[1]["recognized_project_id"]
                        assert "no_project_name" in mixed[1]["warning_flags"]
                        nonliteral = grouped["nonliteral"]
                        assert [float(row["split_amount"]) for row in nonliteral] == [31.17, 68.83]
                        assert all(not row["recognized_project_id"] for row in nonliteral)
                        assert all(row["recognized_project_state"] == "unmatched" for row in nonliteral)
                        assert all(not row["project_name"] for row in nonliteral)
                        assert all(row["project_group"] == "raw:" + EMPTY_PROJECT_BUCKET_ID for row in nonliteral)
                        assert all(row["project_group"] not in {"A", "ALL"} for row in nonliteral)
                        # Source-item/work evidence may remain; no contract may be invented.
                        assert all(not row["contract_allocation"].get("contract_id") for row in nonliteral)
                        if pass_number:
                            assert leaves == previous
                        previous = leaves
                        await cur.execute("select to_jsonb(s) as value from source_transactions s order by record_key")
                        assert await cur.fetchall() == original
        finally:
            await repo._pool.close()

    _run_async(scenario())
