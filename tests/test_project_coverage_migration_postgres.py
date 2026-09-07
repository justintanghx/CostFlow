"""Coverage deduplication preserves exact rollback data and transactionality."""

import os

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

from tests.test_business_api_postgres_roundtrip import _ADMIN_DSN_ENV, _schema_scoped_sql
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["057"], indirect=True)
def test_coverage_migration_is_lossless_and_can_restore_legacy_arrays(postgres_dsn):
    admin_dsn = make_conninfo(os.environ[_ADMIN_DSN_ENV], options=conninfo_to_dict(postgres_dsn)["options"])
    with psycopg.connect(admin_dsn) as conn:
        schema = conn.execute("select current_schema()").fetchone()[0]
        jobs = [f"historical-job-{index:04d}" for index in range(1000)]
        for project in ("coverage-a", "coverage-b"):
            conn.execute("insert into business_project_analysis_heads(org_id,project_id,revision,schema_version,manifest) "
                         "values('local',%s,1,'project_analysis.v8','{}')", (project,))
            for view in ("cost_code", "payment", "supplier"):
                conn.execute("insert into business_project_runtime_snapshots"
                             "(org_id,project_id,revision,view_key,contract_version,payload,manifest,content_hash,included_terminal_jobs) "
                             "values('local',%s,1,%s,'test','{}','{}',%s,%s)", (project, view, "a" * 64, Jsonb(jobs)))
        conn.commit()
        migration = _schema_scoped_sql("business_api/sql/058_project_fact_coverage.sql", schema)
        # A failed migration leaves the original rollback representation intact.
        with pytest.raises(psycopg.errors.DivisionByZero), conn.transaction():
            conn.execute(migration)
            conn.execute("select 1/0")
        assert conn.execute("select to_regclass('business_project_terminal_coverage')").fetchone()[0] is None
        assert conn.execute("select included_terminal_jobs from business_project_runtime_snapshots limit 1").fetchone()[0] == jobs
        conn.execute(migration)
        assert conn.execute("select count(*) from business_project_terminal_coverage").fetchone()[0] == 1
        assert conn.execute("select count(*) from business_project_runtime_snapshots where included_terminal_jobs='[]'").fetchone()[0] == 6
        result = conn.execute("select coverage.job_ids from business_project_runtime_snapshots snapshot "
                              "join business_project_terminal_coverage coverage on coverage.org_id=snapshot.org_id "
                              "and coverage.content_hash=snapshot.terminal_coverage_hash").fetchall()
        assert len(result) == 6 and all(row[0] == jobs for row in result)
        # Exact prerequisite if the operator rolls the server back to v8 code.
        conn.execute("update business_project_runtime_snapshots snapshot set included_terminal_jobs=coverage.job_ids "
                     "from business_project_terminal_coverage coverage where coverage.org_id=snapshot.org_id "
                     "and coverage.content_hash=snapshot.terminal_coverage_hash")
        restored = conn.execute("select included_terminal_jobs from business_project_runtime_snapshots").fetchall()
        assert len(restored) == 6 and all(row[0] == jobs for row in restored)
