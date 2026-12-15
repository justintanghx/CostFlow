"""The project directory must retain both deployed TEXT and fixture JSONB types."""

import pytest
from psycopg import Connection
from psycopg.rows import dict_row

from business_api.postgres_read_models import _json_dict
from business_api.project_grouping import project_directory_sql
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn

# These fixed CTE relations shadow all unqualified names used by the real
# directory query. No real data, schema, permissions or common fixture changes.
RELATED = """
source_transactions(org_id,source_key,record_key,is_deleted) AS (
 VALUES ('local'::text,'fixture'::text,'active'::text,0),
        ('local','fixture','deleted',1),('local','fixture','ignored',0)),
business_flow_projection_leaf_rows(
 org_id,source_key,record_key,is_leaf,recognized_project_id,recognized_project_state,
 project_name,recognized_project_name) AS (
 VALUES ('local'::text,'fixture'::text,'active'::text,true,''::text,'auto'::text,'Unnormalized','Example'::text),
        ('local','fixture','deleted',true,'','auto','Deleted','Deleted'),
        ('local','fixture','ignored',true,'','ignored','Ignored','Ignored')),
cloud_contract_ledger(org_id,id,project_id,is_deleted) AS (
 VALUES ('local'::text,'fixture-contract'::text,'raw:Example'::text,0),
        ('local','fixture-line-head','standard',0)),
cloud_contract_ledger_lines(org_id,contract_id,project_id,is_deleted) AS (
 VALUES ('local'::text,'fixture-line-head'::text,'raw:From Line'::text,0))
"""
MASTER_VALUES = {
    "text": """
      ('local'::text,'null'::text,'N'::text,'N'::text,NULL::text,1,0),
      ('local','empty','E','E','',1,0),
      ('local','invalid','I','I','not json',1,0),
      ('local','json','J','J','{"x":1}',1,0)
    """,
    "jsonb": """
      ('local'::text,'null'::text,'N'::text,'N'::text,NULL::jsonb,1,0),
      ('local','json','J','J','{"x":1}'::jsonb,1,0),
      ('local','json-null','JN','JN','null'::jsonb,1,0),
      ('local','json-empty-string','ES','ES','""'::jsonb,1,0)
    """,
}


@pytest.mark.parametrize("storage_type", ("text", "jsonb"))
def test_project_directory_preserves_native_raw_json_type_and_values(postgres_dsn, storage_type):
    prefix = (
        "WITH cloud_project_master(org_id,project_id,project_number,project_name,raw_json,revision,is_deleted) "
        f"AS (VALUES {MASTER_VALUES[storage_type]}), {RELATED}"
    )
    with Connection.connect(postgres_dsn, row_factory=dict_row) as conn:
        with conn.transaction(force_rollback=True):
            conn.execute("set transaction isolation level repeatable read read only")
            conn.execute("set local statement_timeout='20s'")
            master = conn.execute(prefix + " select * from cloud_project_master order by project_id").fetchall()
            rows = conn.execute(
                prefix + f" select p.*,pg_typeof(p.raw_json)::text as raw_type "
                f"from {project_directory_sql()} p order by project_id"
            ).fetchall()
            if storage_type == "jsonb":
                literal = "'{\"original_name_group\":true}' as raw_json"
                current = project_directory_sql()
                assert current.count(literal) == 1
                old = current.replace(literal, "'{\"original_name_group\":true}'::jsonb as raw_json")
                old_rows = conn.execute(
                    prefix + f" select * from {old} p order by project_id"
                ).fetchall()
                assert [{key: value for key, value in row.items() if key != "raw_type"}
                        for row in rows] == old_rows

    assert len(rows) == 6
    assert {row["raw_type"] for row in rows} == {storage_type}
    physical = [{key: value for key, value in row.items() if key != "raw_type"}
                for row in rows if not row["project_id"].startswith("raw:")]
    assert physical == master  # Includes native NULL, empty, invalid and JSON values.
    virtual = [row for row in rows if row["project_id"].startswith("raw:")]
    assert {row["project_id"] for row in virtual} == {"raw:Example", "raw:From Line"}
    for row in virtual:
        assert row["project_number"] == ""
        assert row["project_name"] == row["project_id"][4:]
        assert row["org_id"] == "local"
        assert row["revision"] == row["is_deleted"] == 0
        assert isinstance(row["raw_json"], str if storage_type == "text" else dict)
        assert _json_dict(row["raw_json"]) == {"original_name_group": True}
