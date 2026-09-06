"""Retained split tombstones survive real rebuilds and source changes."""

import pytest

from business_api.flow_leaf_projection import rebuild_flow_leaf_projection
from business_api.models import MutationDryRunRequest, UserContext
from business_api.postgres_mutations import _materialize_automatic_projection_tree
from business_api.postgres_repository import PostgresBusinessRepository
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_leaf_flow_projection_jobs import _cost_code_rows, _project_rows, _source_row
from tests.test_master_edit_history_postgres import _commit

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("source_filter", ["speed_lark", "", "ramp"])
def test_deleted_automatic_leaf_and_whole_tree_stay_deleted_after_rebuild(postgres_dsn, source_filter):
    _run_async(_deleted_tree(postgres_dsn, source_filter))


async def _deleted_tree(dsn, source_filter):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin")
    source = _source_row()
    if source_filter:
        source["source_key"] = source_filter
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            for project in _project_rows():
                await cur.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name) values('local',%s,%s,%s)",
                                  (project["project_id"], project["project_number"], project["project_name"]))
            for code in _cost_code_rows():
                await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values('local',%s,%s,%s)",
                                  (code["code"], code["description"], code["level"]))
            await cur.execute("insert into source_transactions(source_key,record_key,amount,flow_split_amount,sw_project_addr,sw_cost_code,desc_project,desc_details) "
                              "values(%s,%s,%s,%s,%s,%s,%s,%s)", tuple(source[key] for key in (
                                  "source_key", "record_key", "amount", "flow_split_amount", "sw_project_addr", "sw_cost_code", "desc_project", "desc_details")))
            assert await rebuild_flow_leaf_projection(cur, source_key=source_filter, output_revision=1) == 3
            await cur.execute("select * from business_flow_projection_leaf_rows order by sort_order,row_id")
            original = [dict(row) for row in await cur.fetchall()]
            parent = next(row for row in original if not row["parent_row_id"])
            leaves = [row for row in original if row["is_leaf"]]
            # Existing first-edit materialization; structural entry is validated
            # separately from this real delete/rebuild/restore terminal.
            await _materialize_automatic_projection_tree(cur, MutationDryRunRequest(operation="update", entity_type="split_row",
                entity_id=leaves[0]["row_id"], expected_revision=1, field_key="split_amount", client_mutation_id="fixture"), row_id=leaves[0]["row_id"])

    async def mutate(row, operation):
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select coalesce((select revision from business_revisions where entity_key=%s),revision) as token "
                                  "from split_rows where row_id=%s", (f"split_row:{row['row_id']}", row["row_id"]))
                revision = (await cur.fetchone())["token"]
        await _commit(repository, user, "split_row", row["row_id"], operation=operation, revision=revision,
                      payload={"recognized_project_id": row["recognized_project_id"], "record_id": row["record_id"]})

    await mutate(leaves[0], "delete")
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            for revision in (2, 3):
                # Source changes refresh surviving automatic amounts, while
                # the user's deleted leaf is never recreated.
                await cur.execute("update source_transactions set amount='200',flow_split_amount='120 | 80',revision=revision+1")
                assert await rebuild_flow_leaf_projection(cur, source_key=source_filter, output_revision=revision) == 2
                await cur.execute("select row_id,split_amount from business_flow_projection_leaf_rows where is_leaf")
                current = await cur.fetchall()
                assert len(current) == 1 and current[0]["row_id"] == leaves[1]["row_id"]
                assert float(current[0]["split_amount"]) == 80
    await mutate(parent, "delete")
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            assert await rebuild_flow_leaf_projection(cur, source_key=source_filter, output_revision=4) == 0
            await cur.execute("select count(*) as count from business_flow_projection_leaf_rows")
            assert (await cur.fetchone())["count"] == 0
    for row in (parent, *leaves):
        await mutate(row, "restore")
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            assert await rebuild_flow_leaf_projection(cur, source_key=source_filter, output_revision=5) == 3
            await cur.execute("select sum(split_amount) as amount from business_flow_projection_leaf_rows where is_leaf")
            assert float((await cur.fetchone())["amount"]) == 200
            await cur.execute("select project_name,cost_code from split_rows where row_id=%s", (parent["row_id"],))
            restored = await cur.fetchone()
            assert restored["project_name"] == parent["project_name"] and restored["cost_code"] == parent["cost_code"]
    await repository._pool.close()
