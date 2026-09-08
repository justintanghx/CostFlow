"""The input-seal migration preserves eager/rollback data and access rights."""

import os

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

from tests.test_business_api_postgres_roundtrip import _ADMIN_DSN_ENV, _schema_scoped_sql
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["058"], indirect=True)
def test_financial_seal_migration_is_atomic_and_preserves_legacy_authority(postgres_dsn):
    admin_dsn = make_conninfo(os.environ[_ADMIN_DSN_ENV], options=conninfo_to_dict(postgres_dsn)["options"])
    with psycopg.connect(admin_dsn) as conn:
        schema = conn.execute("select current_schema()").fetchone()[0]
        values = {"summary_dynamic_cost": 123.45, "financial_output_revision": 1}
        conn.execute("insert into business_project_rollup_snapshot_rows(output_revision,org_id,project_id,values) "
                     "values(1,'local','seal-migration',%s)", (Jsonb(values),))
        conn.commit()
        migration = _schema_scoped_sql("business_api/sql/059_project_financial_input_seals.sql", schema)
        with pytest.raises(psycopg.errors.DivisionByZero), conn.transaction():
            conn.execute(migration)
            conn.execute("select 1/0")
        assert conn.execute("select count(*) from information_schema.columns where table_schema=%s "
                            "and table_name='business_project_rollup_snapshot_rows' and column_name='input_proof'",
                            (schema,)).fetchone()[0] == 0
        conn.execute(migration)
        row = conn.execute("select values,input_proof,input_hash from business_project_rollup_snapshot_rows").fetchone()
        assert row == (values, None, None)
        conn.commit()
    with psycopg.connect(postgres_dsn) as runtime:
        assert runtime.execute("select values from business_project_rollup_snapshot_rows").fetchone()[0] == values
        # An eager publisher can still use the old INSERT column list.
        runtime.execute("insert into business_project_rollup_snapshot_rows(output_revision,org_id,project_id,values) "
                        "values(2,'local','seal-migration',%s)", (Jsonb(values),))
        runtime.commit()
        with pytest.raises(psycopg.errors.CheckViolation), runtime.transaction():
            runtime.execute("insert into business_project_rollup_snapshot_rows"
                            "(output_revision,org_id,project_id,values,input_hash) "
                            "values(3,'local','seal-migration',%s,%s)", (Jsonb(values), "a" * 64))
        assert runtime.execute("select count(*) from business_project_rollup_snapshot_rows").fetchone()[0] == 2
