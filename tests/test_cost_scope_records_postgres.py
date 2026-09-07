"""Cost reads retain same-record project membership without changing leaf facts."""

import uuid

from psycopg import Connection
from psycopg.rows import dict_row

from business_api.analysis_projections import _load_cost_scope
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import rebuild_project_analysis
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import _seed

postgres_dsn = _postgres_dsn


def test_same_record_projects_are_sorted_unique_and_do_not_rewrite_cost_facts(postgres_dsn):
    async def prepare():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await rebuild_project_analysis(cur, {
                        "job_id": uuid.uuid4().hex, "project_ids": ["project-1"],
                    })
        finally:
            await repository._pool.close()

    _run_async(prepare())
    with Connection.connect(postgres_dsn, row_factory=dict_row) as conn:
        def read():
            revisions = {
                row["projection_key"]: row["revision"]
                for row in conn.execute(
                    "select projection_key,revision from business_projection_revisions "
                    "where projection_key in ('flow','project_rollup','contract_rollup')"
                ).fetchall()
            }
            scope = _load_cost_scope(
                lambda sql, params: conn.execute(sql, params).fetchall(),
                org_id="local", project_ids=("project-1",),
                metadata={"component_revisions": revisions},
            )
            return {row["row_id"]: row for row in scope["flows"]}

        before = read()
        for row_id, project, is_leaf in (
            ("foreign-a", "project-2", True),
            ("foreign-b", "project-2", True),
            ("blank-project", "   ", True),
            ("parent-project", "project-3", False),
        ):
            conn.execute(
                "insert into business_flow_projection_leaf_rows "
                "(org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,"
                "recognized_project_id,recognized_project_state,recognized_cost_code,"
                "cost_code,split_amount,output_revision) "
                "select org_id,source_key,record_key,record_id,%s,1,10,%s,%s,'unrecognized',"
                "recognized_cost_code,cost_code,0,output_revision "
                "from business_flow_projection_leaf_rows where org_id='local' "
                "and source_key='ramp' and record_key='published-1' and row_id='published-1-0'",
                (row_id, is_leaf, project),
            )
        after = read()
        assert after.keys() == before.keys()
        for row_id, row in before.items():
            expected = dict(row)
            if row.get("source_key") == "ramp" and row.get("record_key") == "published-1":
                assert row["record_project_ids"] == ["project-1"]
                expected["record_project_ids"] = ["project-1", "project-2"]
            assert after[row_id] == expected
