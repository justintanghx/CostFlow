"""Batch publication identities retain the independently read FLOW semantics."""

import pytest

from business_api.dependency_scopes import DependencyScope, acquire_scope, validate_projection_scope
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import _build_with_transaction_reader
from business_api.read_models import ReadModelUnavailable
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import _seed

postgres_dsn = _postgres_dsn


def test_publication_flow_identities_equal_independent_singletons(postgres_dsn):
    _run_async(_assert_publication_flow_identities(postgres_dsn))


async def _assert_publication_flow_identities(dsn):
    repository = PostgresBusinessRepository(dsn)

    async def read(cur, projects, *, grouped):
        queries = []

        def build(fetchall):
            def counted(sql, params):
                queries.append(sql)
                return fetchall(sql, params)

            provider = PostgresReadModelProvider("", query_runner=counted, query_runner_trust_jsonb=True)
            if grouped:
                return provider.publication_flow_identities(project_ids=projects)
            return {project: provider.scope_status_flow_identity(scope_key=project, authorized_project_ids=(project,))
                    for project in projects}

        return await _build_with_transaction_reader(cur, build), queries

    try:
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                for grouped in (False, True):
                    with pytest.raises(ReadModelUnavailable, match="identity is unavailable"):
                        await read(cur, ("project-1",), grouped=grouped)
                await cur.execute("insert into business_flow_projection_outputs(output_revision) values(0)")
                for grouped in (False, True):
                    with pytest.raises(ReadModelUnavailable, match="identity is unavailable"):
                        await read(cur, ("project-1",), grouped=grouped)
        await _seed(repository)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("insert into source_transactions(source_key,record_key,amount,flow_type,status,is_deleted) values "
                                  "('speed_lark','shared','1','Speed Lark','Approved',0),"
                                  "('ramp','shared','1','Ramp','Approved',0),"
                                  "('speed_lark','parent-only','1','Speed Lark','Approved',0),"
                                  "('speed_lark','deleted','1','Speed Lark','Approved',1),"
                                  "('speed_lark','excluded-from-cost','1','Speed Lark','Draft',0)")
                for source, record, row, project, leaf in (
                    ("speed_lark", "shared", "a", "P-a", True),
                    ("speed_lark", "shared", "b", "P-a", True),
                    ("speed_lark", "shared", "c", "P-b", True),
                    ("ramp", "shared", "d", "P-a", True),
                    ("speed_lark", "parent-only", "e", "P-a", False),
                    ("speed_lark", "deleted", "f", "P-a", True),
                    ("speed_lark", "orphan", "g", "P-a", True),
                    ("speed_lark", "excluded-from-cost", "h", "P-a", True),
                ):
                    await cur.execute("insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,row_id,"
                                      "level,sort_order,is_leaf,recognized_project_id,output_revision) "
                                      "values('local',%s,%s,50000,%s,0,0,%s,%s,1)", (source, record, row, leaf, project))
                await cur.execute("insert into business_flow_projection_outputs(output_revision) values(11)")
                await cur.execute("insert into business_project_analysis_heads(org_id,project_id,revision,schema_version,manifest) "
                                  "values('local','project-1',7,'fixture','{}')")
        projects = ("P-a", "P-b", "P-empty", "project-1")
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                guard = await acquire_scope(cur, DependencyScope(project_ids=projects), write=False)
                independent, original_queries = await read(cur, projects, grouped=False)
                batch, queries = await read(cur, projects, grouped=True)
                assert batch == independent
                assert len(original_queries) == 2 * len(projects)
                assert len(queries) == 1
                assert {project: item["flow_count"] for project, item in batch.items()} == {
                    "P-a": 3, "P-b": 1, "P-empty": 0, "project-1": 2,
                }
                # Existing off-process costs/payments and split leaves do not
                # add physical workflows; dynamic-cost exclusion does not remove them.
                assert batch["project-1"]["flow_projection_revision"] == "7"
                assert batch["P-a"]["flow_projection_revision"] == "11"
                subset, _ = await read(cur, ("P-b",), grouped=True)
                assert subset == {"P-b": independent["P-b"]}
                empty, empty_queries = await read(cur, (), grouped=True)
                assert empty == {} and empty_queries == []
                await validate_projection_scope(cur, guard)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("update source_transactions set is_deleted=1 where source_key='speed_lark' and record_key='shared'")
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                guard = await acquire_scope(cur, DependencyScope(project_ids=projects), write=False)
                independent, _ = await read(cur, projects, grouped=False)
                current, _ = await read(cur, projects, grouped=True)
                assert current == independent
                assert current["P-a"]["flow_count"] == 2 and current["P-b"]["flow_count"] == 0
                await validate_projection_scope(cur, guard)
    finally:
        await repository._pool.close()
