"""A confirmed supplier preview updates flow and off-process rows in one published generation."""

import asyncio
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest

from business_api.compute_projection_jobs import (
    _dead_letter_expired_compute_jobs,
    claim_compute_job,
)
from business_api.models import MutationBatchRequest, MutationDryRunRequest, UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import rebuild_project_analysis
from business_api.runtime_snapshots import normalize_runtime_snapshot
from business_api.vendor_supplier_jobs import rebuild_vendor_resolution
from costflow.services.supplier_recode import supplier_recode_groups
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _move
from tests.test_project_analysis_outputs_postgres import _seed

postgres_dsn = _postgres_dsn


def test_vendor_coverage_uses_latest_leaf_across_projects_and_retains_org_count(postgres_dsn):
    from business_api.vendor_supplier_jobs import (
        _vendor_resolution_coverage_sql,
        validate_vendor_resolution_coverage,
    )

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                for record, deleted in (("shared", 0), ("peer", 0), ("deleted", 1)):
                    await conn.execute("insert into source_transactions(org_id,source_key,record_key,source_batch_id,is_deleted) "
                        "values('local','coverage',%s,'batch',%s)", (record, deleted))
                for index, (record, project, revision, leaf) in enumerate((
                    ("shared", "A", 2, True), ("shared", "B", 5, True),
                    ("shared", "A", 99, False), ("peer", "C", 4, True), ("deleted", "D", 8, True),
                ), 1):
                    await conn.execute("insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,"
                        "record_id,row_id,level,sort_order,is_leaf,recognized_project_id,output_revision) "
                        "values('local','coverage',%s,%s,%s,2,%s,%s,%s,%s)",
                        (record, index, f"coverage:{index}", index, leaf, project, revision))
                for index, (record, revision) in enumerate((("shared", 2), ("peer", 4)), 1):
                    await conn.execute("insert into business_vendor_resolution_rows(org_id,source_key,record_key,record_id,"
                        "source_batch_id,flow_output_revision,output_revision,effective_match_key) "
                        "values('local','coverage',%s,%s,'batch',%s,1,'vendor:matched')", (record, index, revision))
                full = await (await conn.execute(_vendor_resolution_coverage_sql(), ("local",))).fetchone()
                assert full["organization_active_identity_count"] == full["active_identity_count"] == 2
                assert full["current_resolution_count"] == full["stale_revision_count"] == 1
                selected_sql = _vendor_resolution_coverage_sql(record_scoped=True)
                params = ("local", ["coverage"], ["shared"])
                selected = await (await conn.execute(selected_sql, params)).fetchone()
                assert selected["organization_active_identity_count"] == 2 and selected["active_identity_count"] == 1
                with pytest.raises(RuntimeError, match="stale_revision=1"):
                    validate_vendor_resolution_coverage(selected)
                await conn.execute("update business_vendor_resolution_rows set flow_output_revision=5 "
                                   "where source_key='coverage' and record_key='shared'")
                selected = await (await conn.execute(selected_sql, params)).fetchone()
                assert validate_vendor_resolution_coverage(selected)["current_resolution_count"] == 1
                assert selected["organization_active_identity_count"] == 2
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("field,value", [("recognized_cost_code", "01-01-0020"), ("split_amount", "125")])
def test_record_scoped_vendors_publish_after_both_projects_flow_jobs(postgres_dsn, field, value):
    """Another project's pending vendor generation cannot deadlock either job."""
    from business_api.impact import ImpactGraph
    from business_api.vendor_supplier_jobs import (
        VENDOR_RESOLUTION_COVERAGE_SQL,
        validate_vendor_resolution_coverage,
    )
    from tests.test_projection_project_concurrency_postgres import _queue_job

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)

        async def run_one(job_id):
            run = await repository.run_queued_compute_jobs(max_jobs=1, target_job_ids=(job_id,))
            assert len(run.items) == 1 and run.items[0].status == "succeeded", run
            return run

        async def bindings():
            async with repository._pool.connection() as conn:
                return await (await conn.execute("select leaf.record_key,leaf.recognized_project_id,leaf.split_amount,"
                    "leaf.recognized_cost_code,leaf.output_revision,vendor.flow_output_revision,"
                    "vendor.recognized_vendor_name,vendor.output_revision as vendor_output_revision,"
                    "vendor.xmin::text as vendor_physical_version from business_flow_projection_leaf_rows leaf "
                    "join business_vendor_resolution_rows vendor using(org_id,source_key,record_key) "
                    "where leaf.org_id='local' and leaf.is_leaf order by leaf.record_key")).fetchall()

        try:
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values"
                    "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),"
                    "('local','01-01-0010','Labor',3),('local','01-01-0020','Materials',3)")
                for index, source in ((1, "speed_lark"), (2, "ramp")):
                    project, name, key = f"project-{index}", f"Scope Project {index}", f"scope-{index}"
                    await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                        "values('local',%s,%s) on conflict(org_id,project_id) do update set project_name=excluded.project_name",
                        (project, name))
                    await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) values('local',%s,%s)",
                        (key, f"Supplier {index}"))
                    await conn.execute("insert into source_transactions(source_key,record_key,request_no,payee,amount,"
                        "flow_type,status,desc_project,sw_project_addr,sw_cost_code,desc_cost_code,source_batch_id) "
                        "values(%s,%s,%s,%s,'100',%s,'Approved',%s,%s,'01-01-0010','01-01-0010','scope-batch')",
                        (source, key, f"FLOW-{index}" if index == 1 else "", f"Supplier {index}",
                         "Speed Lark" if index == 1 else "Ramp", name, name))
                    await conn.execute("insert into business_source_snapshot_manifests"
                        "(source_key,revision,content_hash,row_count,source_batch_id) values(%s,1,'fixture',1,'scope-batch')", (source,))
            for stage in ("fingerprint_source_rows", "rebuild_split_rows", "rebuild_vendor_resolution",
                          "recalculate_supplier_rollups", "recalculate_contract_rollups", "recalculate_project_rollups"):
                job_id = f"scope-baseline-{stage}"
                async with repository._pool.connection() as conn:
                    await _queue_job(conn, job_id, [])
                    await conn.execute("update business_compute_jobs set job_type=%s,operation_id='scope-baseline' where job_id=%s",
                        (stage, job_id))
                await run_one(job_id)
            before = await bindings()
            assert len(before) == 2 and all(row["output_revision"] == row["flow_output_revision"] for row in before)
            async with repository._pool.connection() as conn:
                leaves = await (await conn.execute("select row_id,recognized_project_id from business_flow_projection_leaf_rows "
                                                  "where is_leaf order by record_key")).fetchall()
            operations = []
            for index, row in enumerate(leaves, 1):
                body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id=row["row_id"],
                    expected_revision=1, field_key=field, client_mutation_id=uuid.uuid4().hex,
                    payload={"project_id": row["recognized_project_id"], "row_id": row["row_id"], "field_key": field, "new_value": value})
                result = await repository.commit_mutation(body,
                    user=UserContext(user_id=f"scope-user-{index}", role="super_admin"),
                    impact=ImpactGraph().resolve("update", "split_row"),
                    operation_id=f"scope-edit-{index}", diagnostics_id=f"scope-edit-{index}")
                operations.append(result.queued_jobs)
            # Deliberately complete both genuine FLOW handlers before either vendor handler.
            for jobs in operations:
                await run_one(next(job.job_id for job in jobs if job.job_type == "rebuild_split_rows"))
            pending = await bindings()
            assert len(pending) == 2 and all(row["output_revision"] > row["flow_output_revision"] for row in pending)
            async with repository._pool.connection() as conn:
                coverage = await (await conn.execute(VENDOR_RESOLUTION_COVERAGE_SQL, ("local",))).fetchone()
                with pytest.raises(RuntimeError, match="stale_revision=2"):
                    validate_vendor_resolution_coverage(coverage)
            for index, jobs in enumerate(operations):
                before_vendor = await bindings()
                vendor_id = next(job.job_id for job in jobs if job.job_type == "rebuild_vendor_resolution")
                await run_one(vendor_id)
                current = await bindings()
                assert current[index]["output_revision"] == current[index]["flow_output_revision"]
                if index == 0:
                    assert current[1]["output_revision"] > current[1]["flow_output_revision"]
                async with repository._pool.connection() as conn:
                    state = await (await conn.execute("select status,attempts from business_compute_jobs where job_id=%s", (vendor_id,))).fetchone()
                    assert state == {"status": "succeeded", "attempts": 1}
                    output = await (await conn.execute("select output.row_count,output.output_revision,"
                        "min(vendor.output_revision) as minimum,max(vendor.output_revision) as maximum "
                        "from business_vendor_resolution_outputs output cross join business_vendor_resolution_rows vendor "
                        "where output.job_id=%s and vendor.org_id='local' group by output.row_count,output.output_revision",
                        (vendor_id,))).fetchone()
                    assert output["row_count"] == 2 and output["maximum"] == output["output_revision"]
                    assert current[index]["vendor_output_revision"] == output["output_revision"]
                    assert current[1 - index] == before_vendor[1 - index]
                    if index == 0:
                        coverage = await (await conn.execute(VENDOR_RESOLUTION_COVERAGE_SQL, ("local",))).fetchone()
                        with pytest.raises(RuntimeError, match="stale_revision=1"):
                            validate_vendor_resolution_coverage(coverage)
            for jobs in operations:
                for job in jobs:
                    if job.job_type not in {"rebuild_split_rows", "rebuild_vendor_resolution"}:
                        await run_one(job.job_id)
            final = await bindings()
            assert [row["recognized_vendor_name"] for row in final] == ["Supplier 1", "Supplier 2"]
            assert all(row["output_revision"] == row["flow_output_revision"] for row in final)
            assert {Decimal(str(row["split_amount"])) for row in final} == {Decimal(125 if field == "split_amount" else 100)}
            assert {row["recognized_cost_code"] for row in final} == ({value} if field == "recognized_cost_code" else {"01-01-0010"})
            async with repository._pool.connection() as conn:
                coverage = await (await conn.execute(VENDOR_RESOLUTION_COVERAGE_SQL, ("local",))).fetchone()
                assert validate_vendor_resolution_coverage(coverage)["current_resolution_count"] == 2
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_confirmed_supplier_codes_publish_identically_for_independent_clients(postgres_dsn):
    _run_async(_publish(postgres_dsn))


async def _publish(dsn):
    repository = PostgresBusinessRepository(dsn)
    clients = [PostgresReadModelProvider(dsn), PostgresReadModelProvider(dsn)]
    user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])

    async def read(client, view):
        return await asyncio.to_thread(client.analysis_projection, view_key=view, project_ids=("project-1",), limit=1000)

    def preview(page, view):
        return SimpleNamespace(scope=SimpleNamespace(project_id="project-1"),
            projection_revision=page["projection_revision"], has_more=page["has_more"],
            rows=normalize_runtime_snapshot(view, page)["rows"])

    try:
        await _seed(repository)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values('local','02-00-0000','Site',1)")
                await cur.execute("update cloud_vendor_master set scope_cost_codes='02-00-0000',scope_codes_manual=true where vendor_id='A'")
                await cur.execute("update cloud_off_process_cost set vendor_id='A',payee='Recipient A' where id='cost'")
                # Persist the existing two-line split topology, as an earlier user split would.
                await cur.execute("""insert into split_rows(
                    org_id,row_id,record_id,record_key,level,sort_order,project_name,cost_code,split_amount,
                    recognized_project_id,recognized_project_name,recognized_project_state,
                    recognized_cost_code,recognized_cost_code_state,recognized_cost_code_desc,is_user_modified)
                    select org_id,row_id,record_id,record_key,level,sort_order,project_name,cost_code,split_amount,
                    recognized_project_id,recognized_project_name,recognized_project_state,
                    recognized_cost_code,recognized_cost_code_state,'Labor',1
                    from business_flow_projection_leaf_rows""")
                await cur.execute("update business_flow_projection_leaf_rows set is_user_modified=true,recognized_cost_code_desc='Labor'")
                await rebuild_vendor_resolution(cur, {"job_id": uuid.uuid4().hex, "project_ids": []})
                await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
        before = [await read(client, "cost_code") for client in clients]
        assert before[0] == before[1]
        subject = preview(before[0], "cost_code")
        suppliers = preview(await read(clients[0], "supplier"), "supplier")
        group = next(group for group in supplier_recode_groups(subject, suppliers) if group["supplier"] == "Recipient A")
        assert group["candidates"] == ("02-00-0000",) and group["off_process_count"] == 1
        assert len(group["targets"]) == 3
        rows = {row["row_key"]: row for row in subject.rows}
        commands = []
        for row_id, _old in group["targets"]:
            descriptor = rows[row_id]["field_mutations"]["recognized_cost_code"]
            commands.append(MutationDryRunRequest(
                operation=descriptor["operation"], entity_type=descriptor["entity_type"], entity_id=descriptor["entity_id"],
                expected_revision=descriptor["expected_revision"], revision_scope=descriptor["revision_scope"],
                field_key=descriptor["field_key"], client_mutation_id=uuid.uuid4().hex,
                payload={**descriptor["payload"], "new_value": "02-00-0000"},
            ))
        result = await repository.commit_mutation_batch(
            MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=commands), user=user,
            operation_id="supplier-confirmation", diagnostics_id="supplier-confirmation")
        assert len(result["history"]["undo"]) == 1 and result["history"]["undo"][0]["edit_count"] == 3
        await _assert_dependency_controls(repository)
        terminal = await repository.run_queued_compute_jobs(max_jobs=50)
        assert terminal.items and all(item.status == "succeeded" for item in terminal.items), terminal.model_dump()
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select job_type,status,project_ids,attempts from business_compute_jobs order by created_at,job_id")
                debug_jobs = [dict(row) for row in await cur.fetchall()]
        revisions = set()
        for view in ("cost_code", "supplier", "fee_category", "payment", "cost_summary_detail"):
            actual = [await read(client, view) for client in clients]
            assert actual[0] == actual[1]
            revisions.add(actual[0]["projection_revision"])
            assert actual[0]["projection_revision"] != before[0]["projection_revision"], (view, terminal.model_dump(), debug_jobs)
            if view == "cost_code":
                changed = [row["values"] for row in actual[0]["rows"] if row["values"].get("row_kind") == "detail"
                           and row["values"].get("vendor_id") == "A"]
                assert len(changed) == 3
                assert {row["recognized_cost_code"] for row in changed} == {"02-00-0000 Site"}
            if view == "supplier":
                values = {row["values"]["vendor_name"]: row["values"] for row in actual[0]["rows"]}
                assert values["Recipient A"]["split_amount"] == 100
                assert values["Recipient A"]["vendor_scope_cost_codes"] == "02-00-0000"
                assert sum(row["split_amount"] for row in values.values()) == 120
        assert len(revisions) == 1
        assert not (await repository.edit_history(user=user.model_copy(update={"user_id": "bob"})))["undo"]
        history = result["history"]
        prior_revision = revisions.pop()
        for direction, label in (("undo", "01-01-0010 Labor"), ("redo", "02-00-0000 Site")):
            action = history[direction][0]["action_id"]
            moved = await _move(repository, user, direction=direction, target=action, revision=history["revision"])
            history = moved["history"]
            run = await repository.run_queued_compute_jobs(max_jobs=50)
            assert run.completed > 0 and run.failed == 0, run.model_dump()
            pages = [await read(client, "cost_code") for client in clients]
            assert pages[0] == pages[1]
            assert pages[0]["projection_revision"] != prior_revision
            prior_revision = pages[0]["projection_revision"]
            values = [row["values"] for row in pages[0]["rows"] if row["values"].get("row_kind") == "detail"
                      and row["values"].get("vendor_id") == "A"]
            assert len(values) == 3 and {row["recognized_cost_code"] for row in values} == {label}

    finally:
        for client in clients:
            client.close()
        await repository._pool.close()

async def _assert_dependency_controls(repository):
    """Coalescing cannot turn a cancelled or failed prerequisite into success."""
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("""select job_id,request_scope->>'_coalesced_into_job_id' as retained
                from business_compute_jobs where status='cancelled' and job_type='rebuild_split_rows' limit 1""")
            pair = await cur.fetchone()
            assert pair and pair["retained"]
            await cur.execute("""select job_id from business_compute_jobs
                where job_type='recalculate_project_rollups' and status='queued' limit 1""")
            downstream = (await cur.fetchone())["job_id"]
            for state, altered, expected in (
                ("queued", "", "queued"), ("failed", "", "queued"),
                ("dead", "", "dead"), ("cancelled", "", "dead"),
                ("succeeded", "user_cancel", "dead"),
                ("succeeded", "different_operation", "dead"),
                ("succeeded", "", "leased"),
            ):
                await cur.execute("savepoint dependency_controls")
                try:
                    await cur.execute("update business_compute_jobs set status='succeeded'")
                    await cur.execute("update business_compute_jobs set status='cancelled' where job_id=%s", (pair["job_id"],))
                    await cur.execute("update business_compute_jobs set status=%s where job_id=%s", (state, pair["retained"]))
                    await cur.execute("update business_compute_jobs set status='queued' where job_id=%s", (downstream,))
                    if altered == "user_cancel":
                        await cur.execute("update business_compute_jobs set cancel_requested_at=now() where job_id=%s", (pair["job_id"],))
                    if altered == "different_operation":
                        await cur.execute("update business_compute_jobs set operation_id='different-operation' where job_id=%s", (pair["retained"],))
                    await _dead_letter_expired_compute_jobs(cur)
                    claimed = await claim_compute_job(cur, worker_id="dependency-test", target_job_id=downstream)
                    await cur.execute("select status from business_compute_jobs where job_id=%s", (downstream,))
                    assert (await cur.fetchone())["status"] == expected, (state, altered)
                    assert bool(claimed) == (expected == "leased"), (state, altered)
                finally:
                    await cur.execute("rollback to savepoint dependency_controls")
                    await cur.execute("release savepoint dependency_controls")
