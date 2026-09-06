"""A confirmed supplier preview updates flow and off-process rows in one published generation."""

import asyncio
import uuid
from types import SimpleNamespace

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
