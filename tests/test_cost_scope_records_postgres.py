"""Cost reads retain same-record project membership without changing leaf facts."""

import uuid

import pytest
from psycopg import Connection
from psycopg.rows import dict_row

from business_api.analysis_projections import _load_cost_scope
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import rebuild_project_analysis
from business_api.widget_projections import _dynamic_events
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import _seed

postgres_dsn = _postgres_dsn


def test_single_project_cost_and_payment_reads_bound_their_source_lookups(postgres_dsn):
    async def prepare():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
        finally:
            await repository._pool.close()

    _run_async(prepare())
    with Connection.connect(postgres_dsn, row_factory=dict_row) as conn:
        conn.execute("insert into source_transactions(source_key,record_key,request_no,amount,flow_type,status) "
                     "select 'ramp','unrelated-'||n,'2026083101','1','Ramp','Approved' "
                     "from generate_series(1,5000) n")
        conn.execute("insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,row_id,"
                     "level,sort_order,is_leaf,recognized_project_id,recognized_project_state,recognized_cost_code,"
                     "cost_code,split_amount,output_revision) "
                     "select 'local','ramp','unrelated-'||n,10000+n,'unrelated-'||n,0,0,true,"
                     "'project-2','confirmed','01-01-0010','01-01-0010',1,1 from generate_series(1,5000) n")
        conn.execute("insert into source_transactions(source_key,record_key,request_no,amount,flow_type,status) "
                     "select 'ramp','selected-'||n,'2026083101','1','Ramp','Approved' "
                     "from generate_series(1,1000) n")
        conn.execute("insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,row_id,"
                     "level,sort_order,is_leaf,recognized_project_id,recognized_project_state,recognized_cost_code,"
                     "cost_code,split_amount,output_revision) "
                     "select 'local','ramp','selected-'||n,20000+n,'selected-'||n,0,0,true,"
                     "'project-1','confirmed','01-01-0010','01-01-0010',1,1 from generate_series(1,1000) n")
        # Preserve real existing parent/leaf states as well as ordinary trees:
        # a leaf in project 2 is also the parent of a project 1 leaf.
        conn.execute("insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,row_id,"
                     "parent_row_id,level,sort_order,is_leaf,recognized_project_id,recognized_project_state,"
                     "recognized_cost_code,cost_code,split_amount,output_revision) values "
                     "('local','ramp','published-1',901,'root','',0,0,false,'project-1','confirmed',"
                     "'01-01-0010','01-01-0010',57,1),"
                     "('local','ramp','published-1',901,'parent-leaf','root',1,0,true,'project-2','confirmed',"
                     "'01-01-0010','01-01-0010',7,1)")
        conn.execute("update business_flow_projection_leaf_rows set parent_row_id='parent-leaf',level=2 "
                     "where row_id='published-1-0'")
        conn.execute("update business_flow_projection_leaf_rows set parent_row_id='root',level=1 "
                     "where row_id='published-1-1'")
        conn.execute('insert into cell_state(org_id,record_id,"column",value,revision,updated_at) values '
                     "('local',901,'amount','123',3,1),('local',901,'remark','manual remark',4,1),"
                     "('local',902,'include_in_dynamic','no',5,1)")
        conn.execute("set local jit=off")
        payment_queries = []

        def fetch(sql, params):
            if "canonical_flow_cost_facts.v1" in sql:
                payment_queries.append((sql, params))
            return conn.execute(sql, params).fetchall()

        events = _dynamic_events(fetch, org_id="local", project_ids=("project-1",))
        assert [event[3] for event in events] == [1050, 15]

        class ScopeRead(Exception):
            pass

        cost_queries = []

        def cost_rows(projects):
            rows = []
            def read(sql, params):
                if "selected_scope_rows as (" in sql:
                    cost_queries.append((projects, sql, params))
                    rows.extend(conn.execute(sql, params).fetchall())
                    raise ScopeRead
                return []
            with pytest.raises(ScopeRead):
                _load_cost_scope(read, org_id="local", project_ids=projects, metadata={
                    "component_revisions": {"flow": 1, "project_rollup": 1, "contract_rollup": 1}})
            return rows

        rows = cost_rows(("project-1",))
        assert len(rows) == 1002
        rows = [row for row in rows if row["record_key"] == "published-1"]
        assert {row["row_id"] for row in rows} == {"published-1-0", "published-1-1"}
        assert all(row["split_amount"] == 25 and row["flow_amount"] == "123"
                   and row["remark"] == "manual remark" for row in rows)
        assert all(row["record_project_ids"] == ["project-1", "project-2"] for row in rows)
        combined = cost_rows(("project-1", "project-2"))
        assert "parent-leaf" not in {row["row_id"] for row in combined}
        assert "parent-leaf" in {row["row_id"] for row in cost_rows(("project-2",))}
        original = conn.execute("select amount,remark from source_transactions "
                                "where source_key='ramp' and record_key='published-1'").fetchone()
        assert original["amount"] == "50" and original["remark"] in (None, "")

        sql, params = payment_queries[0]
        plan = conn.execute("explain (analyze, format json) " + sql, params).fetchone()["QUERY PLAN"][0]["Plan"]
        nodes = []
        def walk(node):
            nodes.append(node)
            for child in node.get("Plans", ()):
                walk(child)
        walk(plan)
        source_visits = sum(node["Actual Rows"] * node["Actual Loops"] for node in nodes
                            if node.get("Relation Name") == "source_transactions")
        leaf_probes = max(node["Actual Loops"] for node in nodes
                          if node.get("Relation Name") == "business_flow_projection_leaf_rows")
        print({"unrelated_sources": 5000, "source_visits": source_visits, "leaf_probes": leaf_probes})
        assert source_visits <= 1003 and leaf_probes <= 1003, "One project must not scan or probe every source in its organization"

        assert "canonical_flow_cost_facts as not materialized (" in sql, "Payment retains its existing plan boundary"
        assert all("canonical_flow_cost_facts as not materialized (" in statement
                   for projects, statement, _ in cost_queries if len(projects) > 1)
        _, cost_sql, cost_params = cost_queries[0]
        cost_plan = conn.execute("explain (analyze, format json) " + cost_sql, cost_params).fetchone()["QUERY PLAN"][0]
        nodes.clear()
        walk(cost_plan["Plan"])
        canonical_scans = [node for node in nodes if node.get("CTE Name") == "canonical_flow_cost_facts"]
        assert len(canonical_scans) == 1 and canonical_scans[0]["Actual Loops"] == 1, (
            "Single-project cost facts must form one bounded plan instead of expanding their joins into the outer query"
        )
        baseline_sql = cost_sql.replace("canonical_flow_cost_facts as materialized (",
                                        "canonical_flow_cost_facts as not materialized (", 1)
        assert conn.execute(cost_sql, cost_params).fetchall() == conn.execute(baseline_sql, cost_params).fetchall()
        assert any(node["Node Type"] == "Recursive Union" for node in nodes)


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
