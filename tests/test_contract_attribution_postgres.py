"""Real contract assignment uses the line project and applicable child scope."""

import json
import time

import pytest
from psycopg import Connection
from psycopg.rows import dict_row

from business_api.models import MutationDryRunRequest
from business_api.postgres_mutations import apply_contract_row_override_mutation
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.repository import MutationRejected
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_contract_edit_history_postgres import _fixture
from tests.test_master_edit_history_postgres import _commit

postgres_dsn = _postgres_dsn


def test_contract_directory_uses_the_same_header_values_after_concurrent_edit(postgres_dsn):
    with Connection.connect(postgres_dsn, row_factory=dict_row) as conn:
        conn.execute("update cloud_project_master set project_name='Original Project',revision=revision+1 "
                     "where project_id='project-1'")
        conn.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','project-2','New Project')")
        conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) "
                     "values('local','original-vendor','Original Vendor'),('local','new-vendor','New Vendor')")
        conn.execute("insert into cloud_contract_ledger(id,org_id,project_id,vendor_id,vendor_name) "
                     "values('concurrent-contract','local','project-1','original-vendor','Raw Original')")
        conn.commit()
        changed = False

        def racing_query(statement, parameters):
            nonlocal changed
            rows = conn.execute(statement, parameters).fetchall()
            if not changed and "select id as row_key" in statement:
                changed = True
                conn.execute("update cloud_contract_ledger set project_id='project-2',vendor_id='new-vendor',"
                             "vendor_name='Raw New',revision=revision+1 where id='concurrent-contract'")
                conn.commit()
            return rows

        provider = PostgresReadModelProvider("", query_runner=racing_query)
        before = provider.contract_ledger(project_ids=())["contracts"][0]
        after = provider.contract_ledger(project_ids=())["contracts"][0]
        assert changed
        for row, project, vendor, raw, name in (
            (before, "project-1", "original-vendor", "Raw Original", "Original"),
            (after, "project-2", "new-vendor", "Raw New", "New"),
        ):
            assert row["project_id"] == project and row["project_ids"] == [project]
            assert row["vendor_id"] == row["recognized_vendor_id"] == vendor
            assert row["vendor_name"] == raw
            assert row["recognized_vendor_name"] == name + " Vendor"
            assert row["project_name"] == name + " Project"
        assert after["revision"] == before["revision"] + 1


def test_contract_catalog_reads_directories_once_per_page_and_keeps_recognition(postgres_dsn):
    """A production-sized directory must not be scanned for each contract."""
    with Connection.connect(postgres_dsn, row_factory=dict_row) as conn:
        conn.execute("update cloud_project_master set project_name='Header Project',revision=revision+1 "
                     "where project_id='project-1'")
        conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                     "select 'local','catalog-p'||lpad(n::text,3,'0'),'Project '||lpad(n::text,3,'0') "
                     "from generate_series(1,438) n")
        conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) "
                     "select 'local','catalog-v'||lpad(n::text,4,'0'),'Vendor'||lpad(n::text,4,'0') "
                     "from generate_series(1,1773) n")
        conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name,is_deleted) values "
                     "('local','duplicate-a','Duplicate Name',0),('local','duplicate-b','Duplicate Name',0),"
                     "('local','null-name',null,0),('local','deleted-vendor','Deleted Vendor',1)")
        conn.execute("insert into cloud_contract_ledger(id,org_id,project_id,contract_name,vendor_id,vendor_name,contract_amount) "
                     "select 'catalog-c'||lpad(n::text,4,'0'),'local','project-1','Contract '||n,'missing','  vEnDoR0003  ',100 "
                     "from generate_series(1,731) n")
        conn.execute("update cloud_contract_ledger set vendor_id='catalog-v0002',vendor_name='Vendor0003',revision=revision+1 "
                     "where id in ('catalog-c0001','catalog-c0002','catalog-c0009')")
        conn.execute("update cloud_contract_ledger set vendor_name='Duplicate Name',revision=revision+1 where id='catalog-c0004'")
        conn.execute("update cloud_contract_ledger set vendor_name=E'\\tVendor0003',revision=revision+1 where id='catalog-c0005'")
        conn.execute("update cloud_contract_ledger set vendor_name='   ',revision=revision+1 where id='catalog-c0006'")
        conn.execute("update cloud_contract_ledger set vendor_id='null-name',vendor_name='Vendor0003',revision=revision+1 "
                     "where id='catalog-c0008'")
        conn.execute("insert into cloud_custom_cell_values(org_id,view_key,row_key,column_key,value,revision) values "
                     "('local','contract_ledger','catalog-c0001','recognized_vendor_id','catalog-v0042',5),"
                     "('local','contract_ledger','catalog-c0007','recognized_vendor_id','deleted-vendor',7),"
                     "('local','contract_ledger','catalog-c0009','recognized_vendor_id','null-name',9)")
        conn.execute("insert into cloud_contract_ledger_lines(id,org_id,contract_id,project_id,scope_cost_code,split_amount) "
                     "select 'catalog-l'||n||'-'||p,'local','catalog-c'||lpad(n::text,4,'0'),"
                     "'catalog-p'||lpad(p::text,3,'0'),'01-01-0010',case when p<3 then 50 else 0 end "
                     "from generate_series(1,731) n cross join generate_series(1,3) p")
        conn.execute("insert into cloud_contract_ledger_lines(id,org_id,contract_id,project_id,split_amount,is_deleted) "
                     "select 'catalog-deleted-'||n,'local','catalog-c'||lpad(n::text,4,'0'),'catalog-p004',999,1 "
                     "from generate_series(1,256) n")
        conn.commit()
        plans, elapsed = [], []

        def measured_query(statement, parameters):
            plan = conn.execute("explain (analyze, format json) " + statement, parameters).fetchone()
            plans.append(plan["QUERY PLAN"][0]["Plan"])
            started = time.perf_counter()
            rows = conn.execute(statement, parameters).fetchall()
            elapsed.append(time.perf_counter() - started)
            return rows

        provider = PostgresReadModelProvider("", query_runner=measured_query)
        contracts, cursor, pages = [], "", 0
        while True:
            page = provider.contract_ledger(project_ids=(), limit=250, cursor=cursor)
            contracts.extend(page["contracts"])
            pages += 1
            if not page["has_more"]:
                break
            assert page["next_cursor"] and page["next_cursor"] != cursor
            cursor = page["next_cursor"]
        assert pages == 3 and len(contracts) == len({row["id"] for row in contracts}) == 731
        by_id = {row["id"]: row for row in contracts}
        expected = {
            1: ("catalog-v0042", "Vendor0042", "user", 5),
            2: ("catalog-v0002", "Vendor0002", "confirmed", 0),
            3: ("catalog-v0003", "Vendor0003", "confirmed", 0),
            4: ("", "Duplicate Name", "ambiguous", 0),
            5: ("catalog-v0003", "Vendor0003", "confirmed", 0),
            6: ("", "   ", "empty", 0),
            7: ("catalog-v0003", "Vendor0003", "confirmed", 7),
            8: ("null-name", "Vendor0003", "confirmed", 0),
            9: ("null-name", "Vendor0002", "user", 9),
        }
        for number, values in expected.items():
            row = by_id[f"catalog-c{number:04}"]
            assert tuple(row[key] for key in ("recognized_vendor_id", "recognized_vendor_name",
                                              "recognized_vendor_state", "contract_vendor_override_revision")) == values
        assert all(row["project_ids"] == ["catalog-p001", "catalog-p002", "catalog-p003", "project-1"]
                   and row["project_name"] == "Header Project | Project 001 | Project 002 | Project 003" for row in contracts)

        def nodes(plan):
            yield plan
            for child in plan.get("Plans", ()):
                yield from nodes(child)

        scans = [node for plan in plans for node in nodes(plan)
                 if node.get("Node Type") == "Seq Scan" and node.get("Relation Name") in {
                     "cloud_vendor_master", "cloud_project_master", "cloud_contract_ledger_lines"}]
        print("CONTRACT_CATALOG_MEASUREMENT " + json.dumps({
            "contracts": len(contracts), "pages": pages, "sql_seconds": round(sum(elapsed), 4),
            "max_directory_scan_loops": max(node["Actual Loops"] for node in scans),
            "directory_scan_loops": {table: max(node["Actual Loops"] for node in scans
                                                 if node["Relation Name"] == table)
                                     for table in {node["Relation Name"] for node in scans}},
        }))
        assert all(node["Actual Loops"] <= 1 for node in scans), "Directory scans must be bounded by pages, not contracts"

        scoped = PostgresReadModelProvider("", query_runner=lambda sql, params: conn.execute(sql, params).fetchall()
                                          ).contract_ledger(project_ids=("catalog-p001",), limit=250)
        assert len(scoped["contracts"]) == len(scoped["lines"]) == 250
        assert all(row["project_name"] == "Project 001" for row in scoped["contracts"])
        assert {row["project_id"] for row in scoped["lines"]} == {"catalog-p001"}


def test_contract_assignment_uses_line_project_child_scope_and_preserves_siblings(postgres_dsn):
    _run_async(_scenario(postgres_dsn))


async def _scenario(dsn):
    repository, user = await _fixture(dsn)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "update cloud_contract_ledger set project_id='project-2',revision=revision+1 where id='contract-1'"
            )
            await cur.execute(
                "update cloud_contract_ledger_lines set scope_cost_code='01-11-0000',revision=revision+1 where id='line-1'"
            )
            await cur.execute(
                "insert into source_transactions(source_key,record_key,request_no,payee,amount) "
                "values('speed','contract-child-flow','TEST-CONTRACT','Recipient',200)"
            )
            for row_id, code in (
                ("contract-child-a", "01-11-0010"),
                ("contract-child-b", "26-01-0010"),
            ):
                await cur.execute(
                    """insert into business_flow_projection_leaf_rows(
                    org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,
                    recognized_project_id,recognized_cost_code,split_amount,output_revision)
                    values('local','speed','contract-child-flow',910,%s,0,0,true,'project-1',%s,100,1)""",
                    (row_id, code),
                )
    await _commit(
        repository,
        user,
        "contract_row_override",
        "contract-child-a",
        revision=0,
        payload={
            "project_id": "project-1",
            "field_key": "contract_ids",
            "new_value": ["contract-1"],
        },
    )
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "select row_id,contract_ids_json from cloud_contract_row_overrides where row_id like 'contract-child-%'"
            )
            assert [dict(row) for row in await cur.fetchall()] == [
                {"row_id": "contract-child-a", "contract_ids_json": '["contract-1"]'}
            ]
            multiple = MutationDryRunRequest(
                operation="upsert", entity_type="contract_row_override", entity_id="contract-child-a",
                client_mutation_id="contract-child-multiple",
                payload={"project_id": "project-1", "field_key": "contract_ids",
                         "new_value": ["contract-1", "contract-2"]},
            )
            with pytest.raises(MutationRejected, match="one contract"):
                await apply_contract_row_override_mutation(cur, multiple, user)
            body = MutationDryRunRequest(
                operation="upsert",
                entity_type="contract_row_override",
                entity_id="contract-child-b",
                client_mutation_id="contract-child-wrong-scope",
                payload={
                    "project_id": "project-1",
                    "field_key": "contract_ids",
                    "new_value": ["contract-1"],
                },
            )
            with pytest.raises(MutationRejected, match="cost-code scope"):
                await apply_contract_row_override_mutation(cur, body, user)
            await cur.execute(
                "select count(*) as n from cloud_contract_row_overrides where row_id='contract-child-b'"
            )
            assert (await cur.fetchone())["n"] == 0
            # Undo/redo may run before the retained split has been republished.
            # Its current subject still determines whether this contract fits.
            await cur.execute(
                """insert into split_rows(org_id,row_id,record_id,record_key,level,sort_order,
                recognized_project_id,recognized_cost_code,cost_code)
                values('local','contract-child-a',910,'contract-child-flow',0,0,
                       'project-1','01-11-0010','Raw source code')"""
            )
            await cur.execute(
                "delete from business_flow_projection_leaf_rows where row_id='contract-child-a'"
            )
            restored = body.model_copy(
                update={
                    "entity_id": "contract-child-a",
                    "client_mutation_id": "contract-child-retained-restore",
                }
            )
            await apply_contract_row_override_mutation(cur, restored, user, restoring_history=True)
            await cur.execute(
                "select contract_ids_json from cloud_contract_row_overrides where row_id='contract-child-a'"
            )
            assert (await cur.fetchone())["contract_ids_json"] == '["contract-1"]'
