"""Real SQL regression, fresh native fixture only; collect does not start PG.

Fixture schema rewriting mirrors the isolated migration harness. No production
public schema is read. This does not certify runtime controller transport.
"""
import json

import pytest
from psycopg import Connection, sql
from psycopg.rows import dict_row

from scripts import contract_transition_readback as rb
from tests.test_native_import_atomic_postgres import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn

IDENTITY = dict(org_id='local', user_id='owner',
    run_id='a4ed0514-7d8f-4e93-8293-b59417049d27', rebuild_id='a' * 64)


class IsolatedReader:
    def __init__(self, conn):
        self.conn = conn
        self.schema = conn.execute('select current_schema() as name').fetchone()['name']
        from tests.test_business_api_postgres_roundtrip import _SHADOW_SCHEMA_RE
        assert _SHADOW_SCHEMA_RE.fullmatch(self.schema)

    def execute(self, statement, parameters=()):
        statements, _ = rb.snapshot_statement_package(IDENTITY)
        assert statement in statements
        # Only replace the fixed public qualifier, never identifiers from callers.
        statement = statement.replace('public.', sql.Identifier(self.schema).as_string(self.conn) + '.')
        return self.conn.execute(statement, parameters)


def snapshot(conn, business=False, enabled=False):
    with conn.transaction():
        conn.execute('set transaction read only, isolation level repeatable read')
        return rb.read_snapshot(IsolatedReader(conn), IDENTITY, business=business,
                                manual_source_amounts_enabled=enabled)


@pytest.mark.parametrize('postgres_dsn', ['092'], indirect=True)
def test_fixed_projection_sql_and_field_level_manual_preservation(postgres_dsn):
    with Connection.connect(postgres_dsn, row_factory=dict_row, autocommit=True) as conn:
        before = snapshot(conn)
        assert all(value['count'] == 0 for value in before.values())
        assert all(value['count'] == 0 for value in snapshot(conn, business=True).values())
        conn.execute("insert into source_transactions(record_key,source_key,amount,raw_json) "
                     "values('readback-source','speed_lark','40','{}')")
        assert snapshot(conn)['source_transactions'] != before['source_transactions']
        conn.execute("insert into split_rows(row_id,record_id,level,sort_order,is_user_modified,"
                     "split_amount,recognized_project_name,recognized_cost_code,leaf_overrides_json) "
                     "values('1-L1',1,1,1,1,40,'Auto A','01','{\"remark\":\"keep\",\"__amount_origin_v1\":\"auto\"}')")
        legacy = snapshot(conn)
        enabled = snapshot(conn, enabled=True)
        conn.execute("update split_rows set recognized_project_name='Auto B',recognized_cost_code='02',revision=revision+1")
        assert snapshot(conn) == legacy  # note/amount edits never freeze automatic recognition
        assert snapshot(conn, enabled=True) == enabled
        conn.execute('update split_rows set split_amount=41,revision=revision+1')
        assert snapshot(conn)['manual_flow'] != legacy['manual_flow']
        assert snapshot(conn, enabled=True) == enabled
        conn.execute("update split_rows set recognized_project_state='user',recognized_cost_code_state='user',revision=revision+1")
        manual = snapshot(conn, enabled=True)
        conn.execute("update split_rows set recognized_cost_code='03',revision=revision+1")
        assert snapshot(conn, enabled=True)['manual_flow'] != manual['manual_flow']
        conn.execute("insert into cloud_contract_ledger(org_id,id,contract_name,contract_amount) "
                     "values('local','ledger-readback','Work',40)")
        business = snapshot(conn, business=True)
        conn.execute('update cloud_contract_ledger set revision=revision+1')
        assert snapshot(conn, business=True) == business
        conn.execute('update cloud_contract_ledger set contract_amount=41,revision=revision+1')
        assert snapshot(conn, business=True) != business


@pytest.mark.parametrize('postgres_dsn', ['092'], indirect=True)
def test_persisted_receipt_pending_completed_and_identity_binding(postgres_dsn):
    receipt = dict(import_type='contract_ledger', audit_id='audit-readback', operation_id='op',
        diagnostics_id='diag', contract_rebuild={'rebuild_id': IDENTITY['rebuild_id']},
        queued_jobs=[dict(job_id='job-readback', job_type='rebuild_split_rows')])
    with Connection.connect(postgres_dsn, row_factory=dict_row, autocommit=True) as conn:
        conn.execute("insert into file_import_runs(run_id,org_id,user_id,actor_session_id,import_type,"
            "idempotency_key,base_revision,file_hash,file_bytes,parser_version,status,result) "
            "values(%s,'local','owner','session','contract_ledger','readback',0,%s,1,'test','succeeded',%s::jsonb)",
            (IDENTITY['run_id'], 'b' * 64, json.dumps(receipt)))
        conn.execute("insert into business_source_contract_rebuilds(rebuild_id,org_id,actor_user_id,source_hash,"
            "before_hash,before_snapshot,after_hash,after_snapshot,status) "
            "values(%s,'local','owner',%s,%s,'{}',%s,'{}','applied')",
            (IDENTITY['rebuild_id'], 'b' * 64, 'c' * 64, 'd' * 64))
        conn.execute("insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,entity_key,"
            "operation,entity_type,base_revision,revision) values('audit-readback','op','diag','owner','test',"
            "'upsert','test',0,1)")
        conn.execute("insert into business_compute_jobs(job_id,audit_id,operation_id,diagnostics_id,job_type) "
            "values('job-readback','audit-readback','op','diag','rebuild_split_rows')")
        def read(identity=IDENTITY, completed=True):
            with conn.transaction():
                conn.execute('set transaction read only, isolation level repeatable read')
                return rb.read_receipt(IsolatedReader(conn), identity, require_completed=completed)
        assert read(completed=False)['completed_job_count'] == 0
        with pytest.raises(ValueError, match='incomplete'):
            read()
        for key, value in [('user_id', 'other'), ('run_id', 'b4ed0514-7d8f-4e93-8293-b59417049d27')]:
            with pytest.raises(ValueError, match='outcome'):
                read({**IDENTITY, key: value}, False)
        conn.execute("update business_compute_jobs set status='succeeded'")
        assert read()['completed_job_count'] == 1
