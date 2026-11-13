"""Real PostgreSQL job regression for partial manual groups and source IDs."""

import json

import pytest

from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_manual_group_source_reprojection import persisted_group
from tests.test_source_contract_import import parse
from tests.test_source_flow_evidence import payment_source

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize("decision", ["project_clear", "code_clear", "contract_clear", "amount", "delete_one", "delete_all"])
def test_actual_flow_job_preserves_partial_manual_group_and_independent_refresh(postgres_dsn, monkeypatch, decision):
    from business_api.compute_projection_jobs import run_compute_projection_jobs
    from business_api.file_imports import apply_business_file_import
    from business_api.flow_leaf_projection import rebuild_flow_leaf_projection
    from business_api.impact import ImpactGraph

    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1")

    async def verified(parsed):
        return parsed.rows

    monkeypatch.setattr("business_api.source_contract_import.verify_current_capture", verified)

    async def work():
        repo = PostgresBusinessRepository(postgres_dsn)
        source = payment_source()
        rows = persisted_group((40, 60), record_key=source["record_key"])
        chosen = rows[-1]
        chosen.update(recognized_project_id="old-project", recognized_project_state="confirmed")
        if decision == "project_clear":
            chosen.update(recognized_project_id="", recognized_project_state="unmatched",
                leaf_overrides_json={"recognized_project_id": "", "__amount_origin_v1": "auto"})
        elif decision == "code_clear":
            chosen.update(recognized_cost_code="", recognized_cost_code_state="unmatched",
                leaf_overrides_json={"recognized_cost_code": "", "__amount_origin_v1": "auto"})
        elif decision == "amount":
            chosen.update(split_amount=65, leaf_overrides_json={"__amount_origin_v1": "manual"})
        elif decision.startswith("delete"):
            chosen["is_deleted"] = 1
            if decision == "delete_all":
                rows[1]["is_deleted"] = 1
        try:
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name,raw_json) "
                        "values('local','S0047','S0047','975 Berry Ave','{}')")
                    await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level,sort_index) "
                        "values('local','06-11-0030','Framing',3,0)")
                    await cur.execute("insert into source_transactions(record_key,source_key,source_record_id,request_no,amount,raw_json) "
                        "values(%s,%s,%s,%s,%s,%s::jsonb)", tuple(source[k] for k in
                        ("record_key", "source_key", "source_record_id", "request_no", "amount")) + (json.dumps(source["raw_json"]),))
                    fields = tuple(rows[0])
                    for row in rows:
                        await cur.execute("insert into split_rows(org_id," + ",".join(fields) + ") values('local'," +
                            ",".join(["%s"] * len(fields)) + ")", tuple(json.dumps(row[key]) if isinstance(row[key], (dict, list))
                            else row[key] for key in fields))
                    if decision == "contract_clear":
                        await cur.execute("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json,raw_json) "
                            "values('local',%s,'[]','{}')", (chosen["row_id"],))
                    await cur.execute("select to_jsonb(s) as value from split_rows s order by row_id")
                    before = await cur.fetchall()
            response = await apply_business_file_import(repo, parse(),
                user=UserContext(user_id="actor", role="super_admin"),
                impact=ImpactGraph().resolve("import", "contract_ledger"),
                operation_id="partial-manual-source-group", diagnostics_id="partial-manual-source-group",
                actor_session_id="test-session")
            job = next(j for j in response["queued_jobs"] if j["job_type"] == "rebuild_split_rows")
            async with repo._pool.connection() as conn:
                result = await run_compute_projection_jobs(conn, max_jobs=1, target_job_id=job["job_id"], worker_id="manual-group-test")
                assert result.completed == 1 and result.failed == 0, result.model_dump()
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    async def read_projection():
                        await cur.execute("select row_id,parent_row_id,level,is_leaf,split_amount,is_user_modified,"
                            "recognized_project_id,recognized_cost_code,warning_flags,contract_allocation "
                            "from business_flow_projection_leaf_rows order by sort_order,row_id")
                        return await cur.fetchall()

                    projected = await read_projection()
                    expected_ids = {row["row_id"] for row in rows if not row["is_deleted"]}
                    assert {row["row_id"] for row in projected} == expected_ids
                    assert len(projected) == len(expected_ids)
                    assert not projected[0]["is_leaf"]
                    assert sum(float(row["split_amount"]) for row in projected if row["is_leaf"]) == {
                        "amount": 105, "delete_one": 40, "delete_all": 0}.get(decision, 100)
                    persisted = {row["row_id"]: row for row in rows}
                    for row in projected:
                        old = persisted[row["row_id"]]
                        assert (row["parent_row_id"], row["level"], float(row["split_amount"]), row["is_user_modified"]) == (
                            old["parent_row_id"], old["level"], old["split_amount"], bool(old["is_user_modified"]))
                        flags = row["warning_flags"]
                        if isinstance(flags, str):
                            flags = json.loads(flags)
                        assert flags[:2] == ["old-diagnostic", "manual_source_item_mapping_required"]
                        assert row["contract_allocation"] == {}
                        if row["is_leaf"]:
                            selected = row["row_id"] == chosen["row_id"]
                            assert row["recognized_project_id"] == (
                                "" if selected and decision == "project_clear" else "S0047")
                            assert row["recognized_cost_code"] == (
                                "" if selected and decision == "code_clear" else
                                "old-code" if selected and decision == "contract_clear" else "06-11-0030")
                    await rebuild_flow_leaf_projection(cur, source_key="payment_lark", output_revision=100)
                    assert await read_projection() == projected
                    await cur.execute("select to_jsonb(s) as value from split_rows s order by row_id")
                    assert await cur.fetchall() == before
                    await cur.execute("select amount,raw_json from source_transactions where record_key=%s", (source["record_key"],))
                    observed = await cur.fetchone()
                    assert observed["amount"] == source["amount"] and observed["raw_json"] == source["raw_json"]
                    if decision == "contract_clear":
                        await cur.execute("select contract_ids_json,is_deleted from cloud_contract_row_overrides where row_id=%s", (chosen["row_id"],))
                        saved = await cur.fetchone()
                        assert json.loads(saved["contract_ids_json"]) == [] and not saved["is_deleted"]
        finally:
            await repo._pool.close()

    _run_async(work())
