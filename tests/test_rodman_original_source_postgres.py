"""Captured Rodman inputs through real HTTP jobs in a disposable PostgreSQL schema."""
import json
from decimal import Decimal
from pathlib import Path

import pytest

from business_api.postgres_repository import PostgresBusinessRepository
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_native_import_atomic_postgres import (
    _split_compensation_client,
    _split_compensation_preserved,
    _split_compensation_state,
    _split_http_run,
)
from tests.test_native_import_atomic_postgres import (
    postgres_dsn as _postgres_dsn,
)
from tests.test_project_analysis_outputs_postgres import _show_fixture_projects_in_cost_summary

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_rodman_original_source_http_postgres_partial_rounding(postgres_dsn):
    from business_api.impact import ImpactGraph
    from business_api.project_rollup_jobs import (
        compute_project_financial_facts,
        load_project_financial_inputs,
    )
    from business_api.source_contract_rebuild import queue_source_contract_projection_jobs

    fixture = json.loads((Path(__file__).parent / "fixtures/rodman_original_source_975.json").read_text(encoding="utf8"))

    async def run():
        repo = PostgresBusinessRepository(postgres_dsn)
        provider = None
        try:
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name) "
                                      "values('local','S0047','S0047','975 Berry Ave')")
                    await _show_fixture_projects_in_cost_summary(cur)
                    await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name,normalized_vendor_name) "
                                      "values('local','VEN-0779','Rodman Construction','rodman construction')")
                    for code in ("06-00-0000", "06-11-0000", "06-11-0030", "08-00-0000", "08-50-0000", "08-50-0010", "08-50-0030"):
                        level = 1 if code[3:] == "00-0000" else 2 if code.endswith("0000") else 3
                        await cur.execute("insert into cloud_cost_code_dict(org_id,code,level) values('local',%s,%s)", (code, level))
                    await cur.execute("insert into source_import_batches(source_batch_id,source_key) values('rodman-fixture','speed_lark')")
                    for source in fixture["sources"]:
                        await cur.execute("insert into source_transactions(source_batch_id,source_key,record_key,source_record_id,request_no,amount,payee,status,flow_type,raw_json) "
                            "values('rodman-fixture',%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)",
                            tuple(source[k] for k in ("source_key", "record_key", "source_record_id", "request_no", "amount", "payee", "status", "flow_type")) + (json.dumps(source["raw_json"]),))
                    for contract in fixture["contracts"]:
                        packet = contract["packet"]
                        await cur.execute("insert into cloud_contract_ledger(org_id,id,project_id,vendor_id,vendor_name,contract_amount,award_status,raw_json) "
                            "values('local',%s,%s,%s,'Rodman Construction',%s,%s,%s)",
                            (contract["id"], contract["project_id"], contract["vendor_id"], contract["contract_amount"], contract["award_status"], json.dumps({"_source_contract": packet})))
                        for detail in packet["source_contract"]["details"]:
                            await cur.execute("insert into cloud_contract_ledger_lines(org_id,id,contract_id,scope_cost_code,project_id,split_amount,raw_json) "
                                "values('local',%s,%s,%s,%s,%s,'{}')", (detail["line_id"], contract["id"], detail["code"], detail["project_id"], detail["amount_minor"] / 100))
                    await cur.execute("insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,entity_key,operation,entity_type,base_revision,revision,actor_session_id,idempotency_key) "
                        "values('rodman-audit','rodman-fixture','rodman-diag','user-1','contract_ledger','import','contract_ledger',0,1,'session-1','rodman-fixture')")
            before = await _split_compensation_state(repo)
            client, provider = _split_compensation_client(repo, postgres_dsn)
            async with client:
                fingerprint = await client.post("/jobs", json={"job_type": "fingerprint_source_rows",
                    "source_key": "speed_lark", "idempotency_key": "rodman-source-fingerprint"})
                assert fingerprint.status_code == 200, fingerprint.text
                await _split_http_run(client, fingerprint.json()["job_id"])
                # Source fingerprints precede the native rebuild's global fence.
                # Exact HTTP runs must not bypass the queue's global FIFO rule.
                async with repo._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        queued = await queue_source_contract_projection_jobs(cur, ImpactGraph().resolve("import", "contract_ledger"),
                            audit_id="rodman-audit", operation_id="rodman-fixture", diagnostics_id="rodman-diag",
                            source_detail="captured Rodman disposable regression", rows_imported=2, rows_skipped=0)
                jobs = {j.job_type: j.job_id for j in queued}
                assert len(jobs) == 5
                for kind in ("rebuild_split_rows", "rebuild_vendor_resolution", "recalculate_contract_rollups", "recalculate_supplier_rollups", "recalculate_project_rollups"):
                    await _split_http_run(client, jobs[kind])
                    if kind == "rebuild_split_rows":
                        # Simulate a retained automatic code from before the contract
                        # was refreshed. The normal contract job must save its repair
                        # in a new FLOW generation, not only derive attribution.
                        async with repo._pool.connection() as conn:
                            async with conn.cursor() as cur:
                                await cur.execute("update business_flow_projection_leaf_rows set "
                                    "recognized_cost_code='08-50-0030',recognized_cost_code_state='confirmed' "
                                    "where is_leaf and coalesce(contract_allocation->>'contract_id','')<>''")
                            await conn.commit()
                # Exercise the ordinary public project_ids-only entry only after
                # the earlier native global queue has finished. Publish its own
                # vendor prerequisite and supplier/financial successors in one
                # operation, not the previous snapshot or another operation's jobs.
                async with repo._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute("select p.output_revision,v.values from business_project_rollup_outputs o "
                            "join business_project_financial_publications p using(output_revision) "
                            "join business_project_financial_versions v using(org_id,project_id,financial_revision) "
                            "where o.job_id=%s and p.project_id='S0047'", (jobs["recalculate_project_rollups"],))
                        native_publication = await cur.fetchone()
                        native_publication_revision = native_publication["output_revision"]
                        native_values = native_publication["values"]
                        assert Decimal(str(native_values["summary_paid_amount"])) == Decimal("200679.35")
                        assert Decimal(str(native_values["summary_incurred_cost"])) == Decimal("308682.27")
                        assert Decimal(str(native_values["summary_dynamic_cost"])) == Decimal("308682.27")
                        await cur.execute("update business_flow_projection_leaf_rows set "
                            "recognized_cost_code='08-50-0030',recognized_cost_code_state='confirmed' "
                            "where is_leaf and coalesce(contract_allocation->>'contract_id','')<>''")
                    await conn.commit()
                public_operation = "rodman-public-reprojection"
                for kind in ("rebuild_vendor_resolution", "recalculate_contract_rollups", "recalculate_supplier_rollups", "recalculate_project_rollups"):
                    public_job = await client.post("/jobs", headers={"X-CostFlow-Operation-Id": public_operation}, json={"job_type": kind,
                        "project_ids": ["S0047"], "idempotency_key": f"rodman-public-{kind}"})
                    assert public_job.status_code == 200, public_job.text
                    assert public_job.json()["operation_id"] == public_operation
                    await _split_http_run(client, public_job.json()["job_id"])
                public_publication_job_id = public_job.json()["job_id"]
            after = await _split_compensation_state(repo)
            _split_compensation_preserved(before, after, original_jobs=False)
            assert len(after["business_compute_jobs"]) == 10
            assert all(j["status"] == "succeeded" and j["attempts"] == 1 for j in after["business_compute_jobs"])
            leaves = [r for r in after["business_flow_projection_leaf_rows"] if r["is_leaf"]]
            assert len(leaves) == 10
            assert sum(Decimal(str(r["split_amount"])) for r in leaves) == Decimal("200679.35")
            repaired = next(r for r in leaves if Decimal(str(r["split_amount"])) == Decimal("53941.39"))
            assert repaired["recognized_cost_code"] == repaired["cost_code"] == "06-11-0030"
            metadata = repaired["contract_allocation"]
            metadata = json.loads(metadata) if isinstance(metadata, str) else metadata
            assert metadata["code"] == "06-11-0000"
            assert metadata["source_work"]["expense_code"] == repaired["recognized_cost_code"]
            assert metadata["amount_minor"] == 5394139 and metadata["contract_id"]
            assert repaired["output_revision"] > min(r["output_revision"] for r in leaves)
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select allocations_json from business_contract_attribution_rows where project_id='S0047'")
                    allocations = [a for row in await cur.fetchall() for a in (json.loads(row["allocations_json"]) if isinstance(row["allocations_json"], str) else row["allocations_json"])]
                    linked = [a for a in allocations if a.get("contract_id")]
                    assert sorted((a["code"], a["amount_minor"]) for a in linked) == [
                        ("06-11-0000", 2697069), ("06-11-0000", 5394139)]
                    assert len(allocations) == 10
                    assert sum(a["amount_minor"] for a in allocations) == 20067935
                    await cur.execute("select count(*) as stale from business_vendor_resolution_rows v "
                        "join (select org_id,source_key,record_key,max(output_revision) as revision "
                        "from business_flow_projection_leaf_rows where is_leaf "
                        "group by org_id,source_key,record_key) f using(org_id,source_key,record_key) "
                        "where v.flow_output_revision<>f.revision")
                    assert (await cur.fetchone())["stale"] == 0
                    inputs = await load_project_financial_inputs(cur, ("S0047",))
                    facts = compute_project_financial_facts(inputs)[0]["S0047"]
                    assert facts.paid == Decimal("200679.35")
                    assert facts.incurred == facts.dynamic == Decimal("308682.27")
                    await cur.execute("select p.output_revision,v.values from business_project_financial_heads h "
                        "join business_project_financial_versions v using(org_id,project_id,financial_revision) "
                        "join business_project_financial_publications p using(org_id,project_id,financial_revision) "
                        "join business_project_rollup_outputs o on o.output_revision=p.output_revision "
                        "where h.project_id='S0047' and o.job_id=%s", (public_publication_job_id,))
                    publication = await cur.fetchone()
                    # Equal financial values may reuse an immutable version, but
                    # this publication must come from the later public job.
                    assert publication["output_revision"] > native_publication_revision
                    published = publication["values"]
                    assert Decimal(str(published["summary_paid_amount"])) == Decimal("200679.35")
                    assert Decimal(str(published["summary_incurred_cost"])) == Decimal("308682.27")
                    assert Decimal(str(published["summary_dynamic_cost"])) == Decimal("308682.27")
                    assert sum(a["amount_minor"] for a in allocations if a["basis"] == "source_contract_amount_conflict") == 0
                    assert sum(a["amount_minor"] for a in allocations if a["basis"] == "source_contract_change_order_conflict") == 1051429
        finally:
            if provider is not None:
                provider.close()
            await repo._pool.close()
    _run_async(run())
