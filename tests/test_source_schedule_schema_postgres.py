"""Disposable 093 schema/ACL rehearsal only, never production migration approval."""

import os
from uuid import uuid4

import pytest

from business_api import source_schedule_schema as schema
from tests.test_business_api_postgres_roundtrip import (
    _SHADOW_SCHEMA_RE,
    _SOURCE_SCHEDULE_PROFILE,
    _SOURCE_SCHEDULE_TABLES,
    _fixture_093_existing_role_revoke,
    _fixture_projection_migrations,
)
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn
pytestmark = pytest.mark.parametrize("postgres_dsn", [_SOURCE_SCHEDULE_PROFILE], indirect=True)


def _schema_name(connection):
    name = connection.execute("select current_schema()").fetchone()[0]
    assert _SHADOW_SCHEMA_RE.fullmatch(name), "only the disposable fixture schema is allowed"
    return name


def _readback(connection, name):
    from psycopg.rows import dict_row

    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(schema.schema_readback_sql().replace("public.", f'"{name}".'))
        return cursor.fetchone()


def test_schedule_schema_is_empty_disabled_restricted_and_versioned(postgres_dsn):
    from psycopg import Connection, errors, sql

    with Connection.connect(postgres_dsn) as connection:
        name = _schema_name(connection)
        schema.validate_schema_readback(_readback(connection, name))
        for table in _SOURCE_SCHEDULE_TABLES:
            assert connection.execute(sql.SQL("select count(*) from {}").format(sql.Identifier(table))).fetchone() == (0,)
            with pytest.raises(errors.InsufficientPrivilege), connection.transaction():
                connection.execute(sql.SQL("delete from {}").format(sql.Identifier(table)))
            with pytest.raises(errors.InsufficientPrivilege), connection.transaction():
                connection.execute(sql.SQL("truncate {}").format(sql.Identifier(table)))
        row = connection.execute("""insert into business_api_source_schedule_configs(org_id,source_id)
            values('local','sfh_contracts') returning enabled,publish_enabled,config_revision,time_zone""").fetchone()
        assert row == (False, False, 1, "Asia/Shanghai")
        # The true runtime role must reject another tenant, not just show RLS in pg_class.
        with pytest.raises(errors.InsufficientPrivilege), connection.transaction():
            connection.execute("insert into business_api_source_schedule_configs(org_id,source_id) values('other','payment')")
        with pytest.raises(errors.CheckViolation), connection.transaction():
            connection.execute("update business_api_source_schedule_configs set publish_enabled=true")
        connection.execute("insert into business_api_source_schedule_heads values('local','sfh_contracts')")
        with pytest.raises(errors.ForeignKeyViolation), connection.transaction():
            connection.execute("insert into business_api_source_schedule_heads values('local','payment')")
        run_id = uuid4()
        row = connection.execute("""insert into business_api_source_schedule_slots
            (org_id,source_id,run_id,slot_date,config_revision,state,claim_id,lease_until,
             trigger_key,trigger_kind,request_hash)
            values('local','sfh_contracts',%s,current_date,1,'ready',%s,now(),'request:fixture','request',%s)
            returning progress,generation""", (run_id, uuid4(), "a" * 64)).fetchone()
        assert row == ({}, 0)
        for assignment in ("state='unknown'", "state='published'", "state='retry_wait'",
                           "generation=4", "request_hash='invalid'", "progress='[]'::jsonb"):
            with pytest.raises(errors.CheckViolation), connection.transaction():
                connection.execute("update business_api_source_schedule_slots set " + assignment)
        with pytest.raises(errors.UniqueViolation), connection.transaction():
            connection.execute("""insert into business_api_source_schedule_slots
                select org_id,source_id,%s,slot_date,config_revision,state,generation,claim_id,
                    lease_until,retry_at,failure_code,publication_receipt,progress,trigger_key,
                    trigger_kind,request_hash,requested_by,actor_session_id,grant_id,created_at
                from business_api_source_schedule_slots""", (uuid4(),))
        connection.rollback()


def test_schedule_readiness_rejects_catalog_acl_and_identity_drift(postgres_dsn):
    from psycopg import Connection, conninfo

    with Connection.connect(postgres_dsn) as runtime:
        name = _schema_name(runtime)
    admin_dsn = conninfo.make_conninfo(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"],
                                     options=f"-c search_path={name}")
    changes = (
        ("drop table business_api_source_schedule_slots", "slots_columns"),
        ("alter table business_api_source_schedule_slots disable row level security", "slots_rls"),
        ("grant delete on business_api_source_schedule_heads to costflow_business", "heads_runtime_grants"),
        ("revoke update on business_api_source_schedule_configs from costflow_business", "configs_runtime_grants"),
        ("grant select on business_api_source_schedule_slots to public", "slots_table_acl"),
        ("grant select(request_hash) on business_api_source_schedule_slots to public", "slots_column_acl"),
        ("alter table business_api_source_schedule_configs alter enabled set default true", "enabled_default_off"),
        ("comment on table business_api_source_schedule_configs is 'unknown'", "configs_version"),
        ("alter table business_api_source_schedule_slots alter state drop not null", "slots_columns"),
        ("create policy extra_read on business_api_source_schedule_slots for select to costflow_business using(true)",
         "slots_policy"),
    )
    for change, expected in changes:
        with Connection.connect(admin_dsn) as admin:
            admin.execute(change)
            admin.execute("set local role costflow_business")
            checks = _readback(admin, name)
            assert checks[expected] is False
            with pytest.raises(ValueError, match="source_schedule_schema_not_ready"):
                schema.validate_schema_readback(checks)
            admin.rollback()
    with Connection.connect(admin_dsn) as admin:
        assert _readback(admin, name)["restricted_role"] is False


def test_candidate_migration_revokes_inherited_defaults_without_seeding(postgres_dsn):
    from psycopg import Connection, sql

    from scripts.phase9_shadow_gate import discover_migrations

    # Ensure the standard runtime/admin isolation checks have already run.
    with Connection.connect(postgres_dsn) as runtime:
        _schema_name(runtime)
    name = f"costflow_lane_a_{uuid4().hex}"
    assert _SHADOW_SCHEMA_RE.fullmatch(name)
    migration = _fixture_projection_migrations(discover_migrations(), _SOURCE_SCHEDULE_PROFILE)[-1]
    with Connection.connect(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"]) as admin:
        roles = {row[0] for row in admin.execute("select rolname from pg_roles where rolname=any(%s)",
                                               (["anon", "authenticated", "service_role"],))}
        admin.execute(sql.SQL("create schema {}").format(sql.Identifier(name)))
        for role in ("public", "costflow_business", *sorted(roles)):
            admin.execute(sql.SQL("alter default privileges in schema {} grant all on tables to {}")
                          .format(sql.Identifier(name), sql.SQL("PUBLIC") if role == "public" else sql.Identifier(role)))
        ddl = _fixture_093_existing_role_revoke(migration.sql, roles).replace("public.", f'"{name}".')
        admin.execute(ddl)
        admin.execute(sql.SQL("grant usage on schema {} to costflow_business").format(sql.Identifier(name)))
        admin.execute("set local role costflow_business")
        schema.validate_schema_readback(_readback(admin, name))
        for table in _SOURCE_SCHEDULE_TABLES:
            assert admin.execute(sql.SQL("select count(*) from {}.{}")
                                 .format(sql.Identifier(name), sql.Identifier(table))).fetchone() == (0,)
        # All default-privilege changes and new objects are transaction-local to this test.
        admin.rollback()
