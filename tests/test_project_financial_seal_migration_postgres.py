"""The input-seal migration preserves eager/rollback data and access rights."""

import os

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

from tests.test_business_api_postgres_roundtrip import _ADMIN_DSN_ENV, _schema_scoped_sql
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_phase9_business_api_deploy import RELEASE_VERSION, deploy

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["059"], indirect=True)
def test_leaf_override_migration_readback_rejects_schema_drift(postgres_dsn):
    admin_dsn = make_conninfo(os.environ[_ADMIN_DSN_ENV], options=conninfo_to_dict(postgres_dsn)["options"])
    with psycopg.connect(admin_dsn) as conn:
        schema = conn.execute("select current_schema()").fetchone()[0]
        conn.execute(_schema_scoped_sql("business_api/sql/060_leaf_cell_overrides.sql", schema))
        readback = _candidate_sql_in_schema(" union all ".join(
            f"select '{token}' where {condition}"
            for token, condition in deploy._leaf_override_schema_checks().items()
        ), schema)
        expected = deploy._MIGRATION_SCHEMA_TOKENS["060"]
        assert {row[0] for row in conn.execute(readback)} == expected
        conn.commit()
        for statement, missing in (
            ("alter table split_rows alter leaf_overrides_json drop not null", "leaf.override_column"),
            ("alter table split_rows alter leaf_overrides_json set default '[]'", "leaf.override_column"),
            ("alter table split_rows drop constraint split_leaf_overrides_object; "
             "alter table split_rows add constraint split_leaf_overrides_object check(true)",
             "leaf.validated_object"),
        ):
            conn.execute(statement)
            assert missing not in {row[0] for row in conn.execute(readback)}
            conn.rollback()
        assert {row[0] for row in conn.execute(readback)} == expected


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


def _candidate_sql_in_schema(statement, schema):
    # This isolated fixture is a shape/security regression, not historical ledger
    # qualification. The real 058 database rehearsal uses unmodified public SQL.
    assert schema.startswith("costflow_lane_a_") and schema.removeprefix("costflow_lane_a_").isalnum()
    return statement.replace("public.", f'"{schema}".').replace("n.nspname='public'", f"n.nspname='{schema}'")


@pytest.mark.parametrize("postgres_dsn", ["058"], indirect=True)
def test_candidate_059_requires_actual_baseline_ledger_before_any_schema_change(postgres_dsn):
    admin_dsn = make_conninfo(os.environ[_ADMIN_DSN_ENV], options=conninfo_to_dict(postgres_dsn)["options"])
    contracts = deploy._migration_contracts(RELEASE_VERSION, candidate_migration_profile=deploy.CANDIDATE_059_PROFILE)
    with psycopg.connect(admin_dsn) as conn:
        schema = conn.execute("select current_schema()").fetchone()[0]
        conn.execute("create table phase9_shadow_migrations(migration_version text primary key, "
                     "filename text not null,sha256 text not null,applied_at timestamptz default now())")
        conn.commit()
        # Never fabricate a baseline ledger from the fixture's current columns.
        with pytest.raises(psycopg.errors.RaiseException, match="candidate baseline"):
            conn.execute(_candidate_sql_in_schema(deploy._candidate_059_migration_sql(contracts), schema))
        conn.rollback()
        assert conn.execute("select count(*) from phase9_shadow_migrations").fetchone()[0] == 0
        assert conn.execute("select count(*) from information_schema.columns where table_schema=%s "
            "and table_name='business_project_rollup_snapshot_rows' and column_name in ('input_proof','input_hash')",
            (schema,)).fetchone()[0] == 0


@pytest.mark.parametrize("postgres_dsn", ["058"], indirect=True)
def test_candidate_059_readback_rejects_constraint_acl_and_index_drift(postgres_dsn):
    admin_dsn = make_conninfo(os.environ[_ADMIN_DSN_ENV], options=conninfo_to_dict(postgres_dsn)["options"])
    contracts = deploy._migration_contracts(RELEASE_VERSION, candidate_migration_profile=deploy.CANDIDATE_059_PROFILE)
    with psycopg.connect(admin_dsn) as conn:
        schema = conn.execute("select current_schema()").fetchone()[0]
        # The generic API fixture grants UPDATE broadly. Restore this table's
        # actual 036 ACL before checking the retained production contract.
        conn.execute("revoke update on business_project_rollup_snapshot_rows from costflow_business")
        conn.execute(_schema_scoped_sql("business_api/sql/059_project_financial_input_seals.sql", schema))
        readback = _candidate_sql_in_schema(deploy._migration_schema_readback_sql(contracts), schema)
        expected = deploy._MIGRATION_SCHEMA_TOKENS["059"]
        assert {row[0] for row in conn.execute(readback)} == expected
        conn.commit()
        for statement, missing in (
            ("alter table business_project_rollup_snapshot_rows alter input_hash set default 'untrusted'", "seal.input_hash"),
            ("alter table business_project_rollup_snapshot_rows disable row level security", "seal.retained_security"),
            ("grant update on business_project_rollup_snapshot_rows to costflow_business", "seal.retained_security"),
            ("grant select(input_hash) on business_project_rollup_snapshot_rows to anon", "seal.retained_security"),
            ("create policy unexpected_policy on business_project_rollup_snapshot_rows using(true)", "seal.retained_security"),
            ("drop index business_project_rollup_snapshot_scope_idx", "seal.legacy_scope_index"),
            ("alter table business_project_rollup_snapshot_rows drop constraint project_financial_input_seal_shape; "
             "alter table business_project_rollup_snapshot_rows add constraint project_financial_input_seal_shape check(true)",
             "seal.validated_pair"),
        ):
            conn.execute(statement)
            assert missing not in {row[0] for row in conn.execute(readback)}
            conn.rollback()
        assert {row[0] for row in conn.execute(readback)} == expected
        conn.commit()
    with psycopg.connect(postgres_dsn) as runtime:
        runtime.execute("insert into business_project_rollup_snapshot_rows(output_revision,org_id,project_id,values) "
                        "values(1,'local','legacy-reader','{}')")
        runtime.commit()
        assert runtime.execute("select input_proof,input_hash from business_project_rollup_snapshot_rows").fetchone() == (None, None)
        for proof, identity in ((None, "a" * 64), ([], "a" * 64), ({}, "invalid"), ({}, None)):
            with pytest.raises(psycopg.errors.CheckViolation), runtime.transaction():
                runtime.execute("insert into business_project_rollup_snapshot_rows"
                    "(output_revision,org_id,project_id,values,input_proof,input_hash) values(2,'local','rejected','{}',%s,%s)",
                    (None if proof is None else Jsonb(proof), identity))
        with pytest.raises(psycopg.errors.InsufficientPrivilege), runtime.transaction():
            runtime.execute("update business_project_rollup_snapshot_rows set input_hash=null")
