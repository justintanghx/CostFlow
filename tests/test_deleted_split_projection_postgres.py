"""Retained split tombstones survive real rebuilds and source changes."""

import pytest

from business_api.flow_leaf_projection import _manual_rows, rebuild_flow_leaf_projection
from business_api.models import MutationDryRunRequest, UserContext
from business_api.postgres_mutations import _materialize_automatic_projection_tree
from business_api.postgres_repository import PostgresBusinessRepository
from costflow.schema import record_id_for_key
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_leaf_flow_projection_jobs import _cost_code_rows, _project_rows, _source_row
from tests.test_master_edit_history_postgres import _commit

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("source_filter", ["speed_lark", "", "ramp"])
def test_deleted_automatic_leaf_and_whole_tree_stay_deleted_after_rebuild(postgres_dsn, source_filter):
    _run_async(_deleted_tree(postgres_dsn, source_filter))


def test_moved_child_survives_old_parent_deletion_and_rebuild(postgres_dsn):
    _run_async(_deleted_tree(postgres_dsn, "", moved_child=True))


async def _deleted_tree(dsn, source_filter, *, moved_child=False):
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

    async def mutate(row, operation, payload=None):
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select coalesce((select revision from business_revisions where entity_key=%s),revision) as token "
                                  "from split_rows where row_id=%s", (f"split_row:{row['row_id']}", row["row_id"]))
                revision = (await cur.fetchone())["token"]
        await _commit(repository, user, "split_row", row["row_id"], operation=operation, revision=revision,
                      payload=payload or {"recognized_project_id": row["recognized_project_id"], "record_id": row["record_id"]})

    if moved_child:
        child = {**leaves[0], "split_amount": float(leaves[0]["split_amount"])}
        new_parent = {**parent, "row_id": "manual-parent", "split_amount": child["split_amount"]}
        fields = ("row_id", "record_id", "parent_row_id", "level", "sort_order", "project_name", "cost_code", "split_amount",
                  "recognized_project_id", "recognized_project_state", "recognized_project_name", "recognized_cost_code",
                  "recognized_cost_code_state", "recognized_cost_code_desc")
        await _commit(repository, user, "split_row", new_parent["row_id"], operation="insert",
                      payload={key: new_parent[key] for key in fields})
        await mutate(child, "update", {**{key: child[key] for key in fields}, "parent_row_id": new_parent["row_id"]})
        await mutate(parent, "delete")
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                assert await rebuild_flow_leaf_projection(cur, source_key=source_filter, output_revision=2) == 2
                await cur.execute("select row_id,parent_row_id,split_amount from business_flow_projection_leaf_rows where is_leaf")
                visible = await cur.fetchall()
                assert len(visible) == 1 and visible[0]["row_id"] == child["row_id"]
                assert visible[0]["parent_row_id"] == new_parent["row_id"]
                assert visible[0]["split_amount"] == child["split_amount"]
        await repository._pool.close()
        return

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


def test_full_rebuild_fetches_only_current_source_split_history(postgres_dsn):
    _run_async(_scoped_history(postgres_dsn))


async def _scoped_history(dsn):
    repository = PostgresBusinessRepository(dsn)
    source = _source_row()
    record_id = record_id_for_key(source["record_key"])
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            for identity, key, number in (("named", source["record_key"], record_id), ("legacy-sibling", "", record_id),
                                           ("inactive-history", "old-source", record_id_for_key("old-source"))):
                await cur.execute("insert into split_rows(row_id,record_id,record_key,level,sort_order,is_deleted,raw_json) "
                                  "values(%s,%s,%s,3,0,1,%s)", (identity, number, key, '{"history":"' + 'x' * 65536 + '"}'))

            class ObservedCursor:
                def __init__(self):
                    self.fetched = []

                async def execute(self, *args):
                    return await cur.execute(*args)

                async def fetchall(self):
                    rows = await cur.fetchall()
                    self.fetched.extend(rows)
                    return rows

            observed = ObservedCursor()
            by_key, by_record = await _manual_rows(observed, sources=[source], full_scope=True)
            assert {row["row_id"] for row in observed.fetched} == {"named", "legacy-sibling"}
            assert {row["row_id"] for row in by_key[source["record_key"]]} == {"named", "legacy-sibling"}
            assert set(by_record) == {record_id}
    await repository._pool.close()
