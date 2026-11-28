"""Cost reads retain same-record project membership without changing leaf facts."""

import os
import uuid

import pytest
from psycopg import Connection, conninfo
from psycopg.rows import dict_row

from business_api.analysis_projections import _load_cost_scope
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import rebuild_project_analysis
from business_api.widget_projections import _dynamic_events
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import _seed

postgres_dsn = _postgres_dsn


def test_contract_cost_scope_avoids_pairwise_catalog_comparisons(postgres_dsn):
    """Deleted-state compatibility must not hide cardinality from PostgreSQL."""
    from costflow.services.contract_ledger_split import reconcile_effective_contract_line_amounts

    admin_dsn = conninfo.make_conninfo(
        os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"],
        options=conninfo.conninfo_to_dict(postgres_dsn)["options"],
    )
    with Connection.connect(admin_dsn) as conn:
        conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name,is_deleted) values "
                     "('local','imported','Imported Vendor',0),('local','manual','Manual Vendor',0),"
                     "('local','null-name',null,0),('local','deleted-vendor','Deleted Vendor',1)")
        conn.execute("insert into cloud_contract_ledger(id,org_id,project_id,contract_name,vendor_id,"
                     "vendor_name,contract_amount,created_at,is_deleted) "
                     "select 'cost-c'||n,'local',case when n>=830 or n in (827,828) then 'project-1' "
                     "else 'peer-project' end,'Contract '||n,'imported','Raw Vendor',100,"
                     "lpad((834-n)::text,4,'0'),case when n=827 then 1 else 0 end "
                     "from generate_series(1,833) n")
        conn.execute("insert into cloud_contract_ledger_lines(id,org_id,contract_id,project_id,"
                     "scope_cost_code,split_amount,created_at) select 'cost-l'||n,'local','cost-c'||n,"
                     "'peer-project','01-01-0010',100,'1' from generate_series(1,775) n")
        conn.execute("insert into cloud_contract_ledger_lines(id,org_id,contract_id,project_id,"
                     "scope_cost_code,split_amount,created_at,is_deleted,raw_json) values "
                     "('manual','local','cost-c829','project-1','01-01-0010',120,'1',0,'{\"user_edited\":true}'),"
                     "('automatic','local','cost-c829','project-1','01-01-0011',50,'2',0,'{}'),"
                     "('null-project','local','cost-c832',null,'01-01-0010',100,'1',0,'{}'),"
                     "('empty-project','local','cost-c833','','01-01-0010',100,'1',0,'{}'),"
                     "('deleted-line','local','cost-c831','project-1','01-01-0010',999,'1',1,'{}'),"
                     "('other-project','local','cost-c828','peer-project','01-01-0010',100,'1',0,'{}'),"
                     "('deleted-header','local','cost-c827','project-1','01-01-0010',100,'1',0,'{}')")
        conn.execute("insert into cloud_custom_cell_values(org_id,view_key,row_key,column_key,value,is_deleted) values "
                     "('local','contract_ledger','cost-c829','recognized_vendor_id','manual',0),"
                     "('local','contract_ledger','cost-c830','recognized_vendor_id','manual',1),"
                     "('local','contract_ledger','cost-c831','recognized_vendor_id','null-name',0),"
                     "('local','contract_ledger','cost-c832','recognized_vendor_id','deleted-vendor',0)")
        # Match the populated catalog statistics used by the production planner.
        conn.execute("analyze cloud_contract_ledger")
        conn.execute("analyze cloud_contract_ledger_lines")

    class ContractQuery(Exception):
        pass

    queries = []
    def capture(sql, params):
        if "select contract.id as contract_id,contract.contract_name," in sql:
            queries.append((sql, params))
            raise ContractQuery
        return []

    with pytest.raises(ContractQuery):
        _load_cost_scope(capture, org_id="local", project_ids=("project-1",), metadata={
            "component_revisions": {"flow": 1, "project_rollup": 1, "contract_rollup": 1}},
            prepared_financial_rows=[{"project_id": "project-1", "values": {}, "output_revision": 1}])
    current_sql, params = queries[0]
    baseline_sql = current_sql.replace("(line.is_deleted=0 or line.is_deleted is null)",
                                       "coalesce(line.is_deleted,0)=0").replace(
        "(contract.is_deleted=0 or contract.is_deleted is null)", "coalesce(contract.is_deleted,0)=0")

    def discarded_pairs(node):
        return node.get("Rows Removed by Join Filter", 0) * node.get("Actual Loops", 0) + sum(
            discarded_pairs(child) for child in node.get("Plans", ()))

    with Connection.connect(postgres_dsn, row_factory=dict_row) as conn:
        conn.execute("set local jit=off")
        current = conn.execute(current_sql, params).fetchall()
        baseline = conn.execute(baseline_sql, params).fetchall()
        assert current == baseline
        assert [(row["contract_id"], row["line_id"]) for row in current] == [
            ("cost-c833", "empty-project"), ("cost-c832", "null-project"),
            ("cost-c831", None), ("cost-c830", None),
            ("cost-c829", "manual"), ("cost-c829", "automatic")]
        assert [row["vendor_name"] for row in current] == ["Imported Vendor"] * 4 + ["Manual Vendor"] * 2
        reconciled = reconcile_effective_contract_line_amounts(current)
        assert reconciled == reconcile_effective_contract_line_amounts(baseline)
        assert [row["split_amount"] for row in reconciled[-2:]] == [120, 50]
        from business_api.project_rollup_jobs import COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION

        def scope(statement):
            def read(sql, parameters):
                if "select contract.id as contract_id,contract.contract_name," in sql:
                    sql = statement
                return conn.execute(sql, parameters).fetchall()
            return _load_cost_scope(read, org_id="local", project_ids=("project-1",), metadata={
                "component_revisions": {"flow": 1, "project_rollup": 1, "contract_rollup": 1}},
                prepared_financial_rows=[{"project_id": "project-1", "output_revision": 1, "values": {
                    "financial_authority_profile": "calculation_2_2_0_p1",
                    "financial_by_cost_code_schema_version": COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION,
                    "financial_by_cost_code": []}}])

        assert scope(current_sql) == scope(baseline_sql)
        for projects in (("empty-project",), ("project-1", "peer-project")):
            scoped_params = (params[0], list(projects), params[2])
            assert conn.execute(current_sql, scoped_params).fetchall() == conn.execute(baseline_sql, scoped_params).fetchall()
        plans = [conn.execute("explain (analyze, format json) " + statement, params).fetchone()["QUERY PLAN"][0]
                 for statement in (baseline_sql, current_sql)]
        counts = [discarded_pairs(plan["Plan"]) for plan in plans]
        print({"contract_rows": 833, "line_rows": 782, "discarded_pairs": counts,
               "execution_ms": [plan["Execution Time"] for plan in plans]})
        assert counts[0] > 100000, "The fixture must reproduce the original pairwise comparison plan"
        assert counts[1] < 10000, "One project must not compare every contract with every active line"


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
        parent_scans = [node for node in nodes if node.get("CTE Name") == "selected_parent_candidates"]
        assert len(parent_scans) == 1 and parent_scans[0]["Actual Loops"] == 1, (
            "Recursive parents must be read once from records belonging to the selected project"
        )
        expected_parents = conn.execute(
            "select count(*) as count from business_flow_projection_leaf_rows parent where exists ("
            "select 1 from business_flow_projection_leaf_rows selected where selected.org_id='local' "
            "and selected.is_leaf and selected.recognized_project_id='project-1' "
            "and selected.org_id=parent.org_id and selected.source_key=parent.source_key "
            "and selected.record_key=parent.record_key)").fetchone()["count"]
        assert parent_scans[0]["Actual Rows"] == expected_parents
        assert expected_parents < 1010, "Five thousand unrelated source records must not enter the parent cache"
        parent_reads = [node for node in nodes if node.get("Relation Name") == "business_flow_projection_leaf_rows"
                        and node.get("Alias") == "parent"]
        assert all(node["Actual Rows"] * node["Actual Loops"] <= expected_parents for node in parent_reads)
        for projects, statement, parameters in cost_queries:
            if len(projects) != 1:
                assert "selected_parent_candidates" not in statement
                continue
            start = statement.index("selected_record_keys as materialized (")
            end = statement.index("selected_scope_rows as (", start)
            original_parent_sql = (statement[:start] + statement[end:]).replace(
                "from selected_parent_candidates parent", "from business_flow_projection_leaf_rows parent", 1)
            # Both selected leaves share ancestors; the foreign-project leaf is
            # itself a parent. Every original raw field and row order must survive.
            assert conn.execute(statement, parameters).fetchall() == conn.execute(original_parent_sql, parameters).fetchall()
        print({"selected_record_parent_rows": expected_parents,
               "parent_cache_rows": parent_scans[0]["Actual Rows"]})


def test_same_record_projects_are_sorted_unique_and_do_not_rewrite_cost_facts(postgres_dsn):
    from costflow.constants import EMPTY_PROJECT_BUCKET_ID

    async def prepare():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository, seed_profile=False)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                      "values('local','project-1','yes')")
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
                expected["record_project_ids"] = ["project-1", "project-2", f"raw:{EMPTY_PROJECT_BUCKET_ID}"]
            assert after[row_id] == expected
