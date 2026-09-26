"""Coverage deduplication preserves exact rollback data and transactionality."""

import os
import sys
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import phase9_business_api_deploy as deploy  # noqa: E402
from phase9_shadow_gate import discover_migrations  # noqa: E402

from tests.test_business_api_postgres_roundtrip import (  # noqa: E402
    _ADMIN_DSN_ENV,
    _schema_scoped_sql,
)
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn  # noqa: E402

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
        conn.commit()
        conn.execute(deploy._restore_legacy_terminal_coverage_sql().replace("public.", f'"{schema}".'))
        restored = conn.execute("select included_terminal_jobs from business_project_runtime_snapshots").fetchall()
        assert len(restored) == 6 and all(row[0] == jobs for row in restored)


@pytest.mark.parametrize("postgres_dsn", ["056"], indirect=True)
@pytest.mark.parametrize("bad_ledger", [False, True])
def test_formal_current_upgrade_readback_retry_and_current_data_recovery(postgres_dsn, bad_ledger):
    admin_dsn = make_conninfo(os.environ[_ADMIN_DSN_ENV], options=conninfo_to_dict(postgres_dsn)["options"])
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        schema = conn.execute("select current_schema()").fetchone()[0]
        # The generic API fixture grants UPDATE broadly; retain the real 036
        # snapshot ACL before validating the current upgrade's security readback.
        conn.execute("revoke update on business_project_rollup_snapshot_rows from costflow_business")

        def scoped(statement):
            return statement.replace("public.", f'"{schema}".').replace("'public'", f"'{schema}'")

        conn.execute("create table phase9_shadow_migrations(migration_version text primary key,filename text,sha256 text)")
        for migration in discover_migrations():
            if migration.version <= "056":
                conn.execute("insert into phase9_shadow_migrations values(%s,%s,%s)",
                             (migration.version, migration.filename, migration.sha256))
        conn.execute("insert into business_project_analysis_heads(org_id,project_id,revision,schema_version,manifest) "
                     "values('local','upgrade-coverage',1,'project_analysis.v8','{}')")
        conn.execute("insert into business_project_runtime_snapshots"
                     "(org_id,project_id,revision,view_key,contract_version,payload,manifest,content_hash,included_terminal_jobs) "
                     "values('local','upgrade-coverage',1,'cost_code','test','{}','{}',%s,%s)",
                     ('a' * 64, Jsonb(['before-upgrade'])))
        # Retain the historical 056-to-060 upgrade/rollback contract.
        contracts = deploy._migration_contracts("2.3.4")
        assert tuple(item['version'] for item in contracts) == tuple(
            f'{number:03d}' for number in range(45, 61)
        )
        if bad_ledger:
            conn.execute("update phase9_shadow_migrations set sha256=%s where migration_version='056'", ('0' * 64,))
            with pytest.raises(psycopg.errors.RaiseException, match='installed migration ledger identity mismatch'):
                conn.execute(scoped(deploy._upgrade_migration_sql(contracts)))
            conn.execute('rollback')
            assert conn.execute("select to_regclass('business_dependency_revisions')").fetchone()[0] is None
            assert conn.execute("select included_terminal_jobs from business_project_runtime_snapshots").fetchone()[0] == ['before-upgrade']
            return
        for _ in range(2):
            conn.execute(scoped(deploy._upgrade_migration_sql(contracts)))
            ledger = '\n'.join(row[0] for row in conn.execute(scoped(deploy._migration_ledger_readback_sql(contracts))))
            observed = '\n'.join(row[0] for row in conn.execute(scoped(deploy._migration_schema_readback_sql(contracts))))
            assert deploy._parse_migration_readback(ledger_stdout=ledger, schema_stdout=observed,
                                                    contracts=contracts)['verified']
        # A later generation must survive rollback preparation; legacy rows with
        # no reference must also remain intact. No earlier database is restored.
        conn.execute("insert into business_project_terminal_coverage values('local',%s,%s)",
                     ('b' * 64, Jsonb(['after-public-write'])))
        conn.execute("update business_project_runtime_snapshots set terminal_coverage_hash=%s", ('b' * 64,))
        conn.execute(scoped(deploy._restore_legacy_terminal_coverage_sql()))
        assert conn.execute("select included_terminal_jobs from business_project_runtime_snapshots").fetchone()[0] == ['after-public-write']
        conn.execute("alter table business_dependency_revisions disable row level security")
        observed = '\n'.join(row[0] for row in conn.execute(scoped(deploy._migration_schema_readback_sql(contracts))))
        with pytest.raises(RuntimeError, match='schema or security readback mismatch'):
            deploy._parse_migration_readback(ledger_stdout=ledger, schema_stdout=observed, contracts=contracts)
        conn.execute("alter table business_dependency_revisions enable row level security")
        for table in ('business_dependency_revisions', 'business_project_terminal_coverage'):
            conn.execute(f"create policy unexpected on {table} for all to costflow_business using(true) with check(true)")
            observed = '\n'.join(row[0] for row in conn.execute(scoped(deploy._migration_schema_readback_sql(contracts))))
            with pytest.raises(RuntimeError, match='schema or security readback mismatch'):
                deploy._parse_migration_readback(ledger_stdout=ledger, schema_stdout=observed, contracts=contracts)
            conn.execute(f"drop policy unexpected on {table}")
