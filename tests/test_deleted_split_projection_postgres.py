"""Retained split tombstones survive real rebuilds and source changes."""

import pytest

from business_api.flow_leaf_projection import _manual_rows, rebuild_flow_leaf_projection
from business_api.models import MutationDryRunRequest, UserContext
from business_api.postgres_mutations import _materialize_automatic_projection_tree
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected, RevisionConflict
from costflow.schema import record_id_for_key
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_leaf_flow_projection_jobs import _cost_code_rows, _project_rows, _source_row
from tests.test_master_edit_history_postgres import _commit

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("tree_mode", ["automatic", "partial", "full"])
def test_deleting_all_children_keeps_parent_noncontributing_and_restore_is_leaf_scoped(postgres_dsn, tree_mode):
    async def scenario(repository, user, source, parent, leaves, mutate):
        del user, source
        try:
            if tree_mode == "partial":
                async with repository._pool.connection() as conn:
                    await conn.execute(
                        "insert into split_rows(row_id,record_id,record_key,parent_row_id,level,sort_order,"
                        "project_name,cost_code,split_amount,revision) "
                        "select row_id,record_id,record_key,parent_row_id,level,sort_order,"
                        "project_name,cost_code,split_amount,1 from business_flow_projection_leaf_rows where row_id=%s",
                        (parent["row_id"],),
                    )

            async def verify(expected, revision):
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await rebuild_flow_leaf_projection(cur, source_key="payment_lark", output_revision=revision)
                        await cur.execute("select row_id,is_leaf,split_amount from business_flow_projection_leaf_rows")
                        result = await cur.fetchall()
                        assert {row["row_id"] for row in result if row["is_leaf"]} == {row["row_id"] for row in expected}
                        assert sum(row["split_amount"] for row in result if row["is_leaf"]) == sum(row["split_amount"] for row in expected)
                        await cur.execute("select is_deleted from split_rows where row_id=%s", (parent["row_id"],))
                        assert (await cur.fetchone())["is_deleted"] == 0

            await mutate(leaves[0], "delete")
            await verify([leaves[1]], 2)
            await mutate(leaves[1], "delete")
            await verify([], 3)
            await verify([], 4)
            await mutate(leaves[0], "restore")
            await verify([leaves[0]], 5)
        finally:
            await repository._pool.close()

    _run_async(_deleted_tree(postgres_dsn, "payment_lark", first_delete="" if tree_mode == "full" else tree_mode, scenario=scenario))


@pytest.mark.parametrize("source_filter", ["speed_lark", "payment_lark", "ramp"])
def test_partial_persisted_parent_does_not_count_again_after_automatic_children_return(postgres_dsn, source_filter):
    async def scenario(repository, user, source, parent, leaves, mutate):
        del user, source, mutate
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    # Historical first edits could retain only the parent input.
                    # Its automatic children are reconstructed from source data.
                    await cur.execute(
                        "insert into split_rows(row_id,record_id,record_key,parent_row_id,level,sort_order,"
                        "project_name,cost_code,split_amount,revision) "
                        "select row_id,record_id,record_key,parent_row_id,level,sort_order,"
                        "project_name,cost_code,split_amount,1 from business_flow_projection_leaf_rows where row_id=%s",
                        (parent["row_id"],),
                    )
                    await cur.execute("select to_jsonb(t) as value from split_rows t")
                    original_input = await cur.fetchall()
                    for revision in (2, 3):
                        await rebuild_flow_leaf_projection(cur, source_key=source_filter, output_revision=revision)
                        await cur.execute("select row_id,is_leaf,split_amount from business_flow_projection_leaf_rows")
                        result = await cur.fetchall()
                        assert {row["row_id"] for row in result if row["is_leaf"]} == {row["row_id"] for row in leaves}
                        assert sum(row["split_amount"] for row in result if row["is_leaf"]) == sum(row["split_amount"] for row in leaves)
                        await cur.execute("select to_jsonb(t) as value from split_rows t")
                        assert await cur.fetchall() == original_input
        finally:
            await repository._pool.close()

    _run_async(_deleted_tree(postgres_dsn, source_filter, first_delete="partial-parent", scenario=scenario))


@pytest.mark.parametrize("source_filter", ["speed_lark", "", "ramp"])
def test_deleted_automatic_leaf_and_whole_tree_stay_deleted_after_rebuild(postgres_dsn, source_filter):
    _run_async(_deleted_tree(postgres_dsn, source_filter))


def test_moved_child_survives_old_parent_deletion_and_rebuild(postgres_dsn):
    _run_async(_deleted_tree(postgres_dsn, "", moved_child=True))


def test_deletion_protects_reidentified_project_with_stale_materialized_inputs(postgres_dsn):
    _run_async(_deleted_tree(postgres_dsn, "speed_lark", first_delete="reidentified-leaf"))


@pytest.mark.parametrize("first_delete", ["parent", "leaf", "legacy-parent"])
def test_first_automatic_delete_checks_entire_subtree_and_publishes_scope(postgres_dsn, first_delete):
    _run_async(_deleted_tree(postgres_dsn, "speed_lark", first_delete=first_delete))


async def _deleted_tree(dsn, source_filter, *, moved_child=False, first_delete="", scenario=None):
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
            if not first_delete:
                await _materialize_automatic_projection_tree(cur, MutationDryRunRequest(operation="update", entity_type="split_row",
                    entity_id=leaves[0]["row_id"], expected_revision=1, field_key="split_amount", client_mutation_id="fixture"), row_id=leaves[0]["row_id"])

    async def mutate(row, operation, payload=None):
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select coalesce((select revision from business_revisions where entity_key=%s),revision) as token "
                                  "from split_rows where row_id=%s", (f"split_row:{row['row_id']}", row["row_id"]))
                stored = await cur.fetchone()
                revision = stored["token"] if stored else row["output_revision"]
        return await _commit(repository, user, "split_row", row["row_id"], operation=operation, revision=revision,
                      payload=payload or {"recognized_project_id": row["recognized_project_id"], "record_id": row["record_id"]})

    if scenario is not None:
        return await scenario(repository, user, source, parent, leaves, mutate)

    if first_delete == "reidentified-leaf":
        target = next(row for row in leaves if row["recognized_project_id"] == "P1")
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await _materialize_automatic_projection_tree(cur, MutationDryRunRequest(operation="update", entity_type="split_row",
                    entity_id=target["row_id"], expected_revision=1, field_key="split_amount", client_mutation_id="fixture"), row_id=target["row_id"])
                await cur.execute("update source_transactions set sw_project_addr='Project Two | Project Two',revision=revision+1")
                await rebuild_flow_leaf_projection(cur, source_key=source_filter, output_revision=2)
                await cur.execute("select recognized_project_id from business_flow_projection_leaf_rows where row_id=%s", (target["row_id"],))
                assert (await cur.fetchone())["recognized_project_id"] == "P2"
                await cur.execute("select recognized_project_id from split_rows where row_id=%s", (target["row_id"],))
                assert (await cur.fetchone())["recognized_project_id"] == "P1"
        restricted = UserContext(user_id="old-project-editor", role="editor", project_ids=["P1"])
        with pytest.raises(MutationRejected) as denied:
            await _commit(repository, restricted, "split_row", target["row_id"], operation="delete", revision=1)
        assert denied.value.code == "project_access_denied"
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select revision,is_deleted from split_rows where row_id=%s", (target["row_id"],))
                row = await cur.fetchone()
                assert row["revision"] == 1 and row["is_deleted"] == 0
                await cur.execute("select count(*) as count from business_mutations")
                assert (await cur.fetchone())["count"] == 0
        await mutate(target, "delete")
        await repository._pool.close()
        return

    if first_delete in {"parent", "legacy-parent"}:
        restricted = UserContext(user_id="restricted", role="editor", project_ids=["P1"])
        with pytest.raises(MutationRejected, match="cannot edit"):
            await _commit(repository, restricted, "split_row", parent["row_id"], operation="delete", revision=1,
                          payload={"recognized_project_id": "P1"})
        with pytest.raises(RevisionConflict):
            await _commit(repository, user, "split_row", parent["row_id"], operation="delete", revision=0)
        from business_api import split_structure

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(split_structure, "MAX_SPLIT_SUBTREE_ROWS", 2)
            with pytest.raises(MutationRejected) as capacity:
                await _commit(repository, user, "split_row", parent["row_id"], operation="delete", revision=1)
            assert capacity.value.code == "split_structure_capacity"
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select count(*) as count from split_rows")
                assert (await cur.fetchone())["count"] == 0
                await cur.execute("select count(*) as count from business_mutations")
                assert (await cur.fetchone())["count"] == 0
                if first_delete == "legacy-parent":
                    await _materialize_automatic_projection_tree(cur, MutationDryRunRequest(operation="update", entity_type="split_row",
                        entity_id=leaves[0]["row_id"], expected_revision=1, field_key="split_amount", client_mutation_id="fixture"), row_id=leaves[0]["row_id"])
                    await cur.execute("update split_rows set record_key=''")
        await mutate(parent, "delete")
        from business_api.change_events import (
            PostgresChangeEventStore,
            canonical_content_hash,
            sse_event_stream,
        )

        store = PostgresChangeEventStore(dsn)
        recipient = UserContext(user_id="second-project-reader", role="viewer", project_ids=["P2"])
        stream = sse_event_stream(store, scope_key="__org__", authorized_project_ids=recipient.project_ids, after_event_id=0)
        try:
            import json

            frame = await anext(stream)
            event = json.loads(next(line[6:] for line in frame.splitlines() if line.startswith("data: ")))
            if event["entity_type"] == "edit_history":
                assert event["scope_key"] == "__org__"
                assert set(event["payload"]) == {"revision"}
                frame = await anext(stream)
                event = json.loads(next(line[6:] for line in frame.splitlines() if line.startswith("data: ")))
            assert event["scope_key"] == "P2"
            assert event["payload"] == {
                "row_id": parent["row_id"], "revision": 2, "is_deleted": True,
                "invalidation": {"global": False, "project_ids": ["P2"]},
            }
            assert event["content_hash"] == canonical_content_hash(event["payload"])
        finally:
            await stream.aclose()
            await store._pool.close()
        with pytest.raises(RevisionConflict):
            await _commit(repository, user, "split_row", leaves[0]["row_id"], operation="update", revision=1,
                          payload={"field_key": "split_amount", "new_value": 50})
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select is_deleted,revision from split_rows")
                assert all(row["is_deleted"] == 1 and row["revision"] == 2 for row in await cur.fetchall())
                await cur.execute("select scope_key from business_change_events where entity_type='split_row'")
                assert {row["scope_key"] for row in await cur.fetchall()} == {"P1", "P2"}
                await cur.execute("select project_ids,request_scope from business_compute_jobs")
                jobs = await cur.fetchall()
                assert jobs and all(set(job["project_ids"]) == {"P1", "P2"} for job in jobs)
                assert all(job["request_scope"]["source_records"] == [{"source_key": source["source_key"], "record_key": source["record_key"]}] for job in jobs)
                assert await rebuild_flow_leaf_projection(cur, source_key=source_filter, output_revision=2) == 0
                from business_api.split_structure import split_history_relations

                relations = await split_history_relations(cur, parent["row_id"], org_id="local")
                assert relations[0]["split_structure"]["topology"] == []
                assert relations[0]["split_structure"]["revision"] > 0
                assert relations[1]["record_key"] == source["record_key"]
        # Source identity and project fan-out must survive removal of the
        # disposable published rows, so explicit restoration queues this record.
        restored = await mutate(parent, "restore")
        assert restored.queued_jobs
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select request_scope from business_compute_jobs")
                assert all(job["request_scope"]["source_records"] == [{"source_key": source["source_key"], "record_key": source["record_key"]}] for job in await cur.fetchall())
                await cur.execute("select record_key from split_rows")
                assert {row["record_key"] for row in await cur.fetchall()} == {source["record_key"]}
        await repository._pool.close()
        return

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


def test_delete_rechecks_project_scope_after_waiting_for_split_record(postgres_dsn):
    _run_async(_scope_changed_while_waiting(postgres_dsn))


async def _scope_changed_while_waiting(dsn):
    import asyncio

    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin")
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            for project in ("P1", "P2"):
                await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local',%s,%s)", (project, project))
            await cur.execute("insert into split_rows(row_id,record_id,level,sort_order,recognized_project_id) values('root',123,1,0,'P1')")
    async with repository._pool.connection() as holder:
        async with holder.cursor() as cur:
            await cur.execute("select pg_backend_pid() as pid,pg_advisory_xact_lock(hashtextextended('costflow-split:local:123',0))")
            pid = (await cur.fetchone())["pid"]
            task = asyncio.create_task(_commit(repository, user, "split_row", "root", operation="delete", revision=1))
            try:
                async with repository._pool.connection() as observer:
                    async with observer.cursor() as observation:
                        for _ in range(200):
                            if task.done():
                                await task
                                raise AssertionError("delete completed without record serialization")
                            await observation.execute("select exists(select 1 from pg_locks where not granted and %s=any(pg_blocking_pids(pid))) as waiting", (pid,))
                            if (await observation.fetchone())["waiting"]:
                                break
                            await asyncio.sleep(0.02)
                        else:
                            raise AssertionError("delete did not wait for split record serialization")
                await cur.execute("insert into split_rows(row_id,record_id,parent_row_id,level,sort_order,recognized_project_id) values('arrived',123,'root',3,1,'P2')")
                await holder.commit()
                with pytest.raises(MutationRejected) as changed:
                    await asyncio.wait_for(task, 5)
                assert changed.value.code == "project_scope_changed"
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select is_deleted from split_rows")
            assert [row["is_deleted"] for row in await cur.fetchall()] == [0, 0]
            await cur.execute("select count(*) as count from business_mutations")
            assert (await cur.fetchone())["count"] == 0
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


def test_subtree_limit_stops_recursive_evaluation_before_full_expansion(postgres_dsn):
    _run_async(_bounded_recursive_query(postgres_dsn))


async def _bounded_recursive_query(dsn):
    from business_api.split_structure import MAX_SPLIT_SUBTREE_ROWS, split_subtree

    repository = PostgresBusinessRepository(dsn)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("""insert into split_rows(row_id,record_id,parent_row_id,level,sort_order)
                select 'row-'||n,123,case when n=0 then null else 'row-0' end,case when n=0 then 1 else 3 end,n
                from generate_series(0,2000) n""")

            class ObservedCursor:
                recursive_query = None

                async def execute(self, query, parameters=()):
                    if "with recursive" in query:
                        self.recursive_query = (query, parameters)
                    return await cur.execute(query, parameters)

                async def fetchone(self):
                    return await cur.fetchone()

                async def fetchall(self):
                    return await cur.fetchall()

            observed = ObservedCursor()
            with pytest.raises(MutationRejected) as capacity:
                await split_subtree(observed, "row-0")
            assert capacity.value.code == "split_structure_capacity"
            query, parameters = observed.recursive_query
            await cur.execute("explain (analyze,format json) " + query, parameters)
            plan = (await cur.fetchone())["QUERY PLAN"][0]["Plan"]
            pending, recursive = [plan], []
            while pending:
                node = pending.pop()
                if node["Node Type"] == "Recursive Union":
                    recursive.append(node)
                pending.extend(node.get("Plans", []))
            assert len(recursive) == 1 and recursive[0]["Actual Rows"] == MAX_SPLIT_SUBTREE_ROWS + 1
    await repository._pool.close()
