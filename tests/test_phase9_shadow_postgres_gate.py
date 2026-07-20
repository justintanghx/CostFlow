"""Bounded real-PostgreSQL probes for the Phase 9 shadow gate."""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib.parse import unquote, urlsplit

import pytest

from business_api.durable_history import (
    HistoryRecord,
    HistorySpec,
    PostgresDurableTargetAdapter,
)
from business_api.import_lifecycle import PostgresImportLifecycleStore

_RUNTIME_DSN_ENV = "COSTFLOW_TEST_POSTGRES_DSN"
_ADMIN_DSN_ENV = "COSTFLOW_TEST_POSTGRES_ADMIN_DSN"
_TARGET_ENV = "COSTFLOW_TEST_POSTGRES_TARGET"
_TARGET_DATABASES = {"shadow": "costflow_shadow", "staging": "costflow_staging"}


def _run_async(coro):
    """Use psycopg's Windows-compatible loop only for real-PG test calls."""
    if sys.platform != "win32":
        return asyncio.run(coro)
    previous_policy = asyncio.get_event_loop_policy()
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        return asyncio.run(coro)
    finally:
        asyncio.set_event_loop_policy(previous_policy)


def _expected_target_database(target: str | None = None) -> str:
    value = (
        str(os.environ.get(_TARGET_ENV, "shadow") if target is None else target).strip().casefold()
    )
    try:
        return _TARGET_DATABASES[value]
    except KeyError as exc:
        raise ValueError(f"{_TARGET_ENV} must be shadow or staging") from exc


@pytest.mark.parametrize(
    ("target", "database"), (("shadow", "costflow_shadow"), ("staging", "costflow_staging"))
)
def test_real_postgres_target_allowlist(target: str, database: str) -> None:
    assert _expected_target_database(target) == database
    with pytest.raises(ValueError, match="shadow or staging"):
        _expected_target_database("production")


@pytest.fixture(scope="module")
def shadow_dsn() -> str:
    try:
        expected_database = _expected_target_database()
    except ValueError as exc:
        pytest.fail(str(exc))
    dsn = str(os.environ.get(_RUNTIME_DSN_ENV) or "").strip()
    if not dsn:
        pytest.skip(f"{_RUNTIME_DSN_ENV} is required for real PostgreSQL acceptance")
    parsed = urlsplit(dsn)
    if parsed.scheme not in {"postgres", "postgresql"}:
        pytest.fail("COSTFLOW_TEST_POSTGRES_DSN must be a PostgreSQL URL")
    if unquote(parsed.path) != f"/{expected_database}":
        pytest.fail(f"COSTFLOW_TEST_POSTGRES_DSN must target {expected_database}")

    from psycopg import Connection

    with Connection.connect(dsn, autocommit=True) as connection:
        if connection.execute("select current_database()").fetchone()[0] != expected_database:
            pytest.fail(f"connected PostgreSQL database is not {expected_database}")
        if connection.execute("select current_user").fetchone()[0] != "costflow_business":
            pytest.fail("runtime PostgreSQL binding must use costflow_business")
    return dsn


@pytest.fixture(scope="module")
def shadow_admin_dsn() -> str:
    try:
        expected_database = _expected_target_database()
    except ValueError as exc:
        pytest.fail(str(exc))
    dsn = str(os.environ.get(_ADMIN_DSN_ENV) or "").strip()
    if not dsn:
        if not str(os.environ.get(_RUNTIME_DSN_ENV) or "").strip():
            pytest.skip("real PostgreSQL bindings are required for shadow acceptance")
        pytest.fail(f"{_ADMIN_DSN_ENV} is required for metadata and cleanup")
    if dsn == str(os.environ.get(_RUNTIME_DSN_ENV) or "").strip():
        pytest.fail("runtime and admin PostgreSQL bindings must be distinct")
    parsed = urlsplit(dsn)
    if (
        parsed.scheme not in {"postgres", "postgresql"}
        or unquote(parsed.path) != f"/{expected_database}"
    ):
        pytest.fail(f"admin PostgreSQL binding must target {expected_database}")
    from psycopg import Connection

    with Connection.connect(dsn, autocommit=True) as connection:
        if connection.execute("select current_database()").fetchone()[0] != expected_database:
            pytest.fail(f"connected PostgreSQL database is not {expected_database}")
        if connection.execute("select current_user = 'costflow_business'").fetchone()[0]:
            pytest.fail("admin PostgreSQL binding must not use costflow_business")
    return dsn


def _connect(dsn: str, *, autocommit: bool = False, row_factory=None):
    from psycopg import Connection

    kwargs = {"autocommit": autocommit}
    if row_factory is not None:
        kwargs["row_factory"] = row_factory
    connection = Connection.connect(dsn, **kwargs)
    connection.execute("set lock_timeout = '2s'")
    connection.execute("set statement_timeout = '15s'")
    connection.execute("set application_name = 'costflow-phase9-shadow-gate-tests'")
    if not autocommit:
        connection.commit()
    return connection


async def _async_connect(dsn: str):
    from psycopg import AsyncConnection
    from psycopg.rows import dict_row

    connection = await AsyncConnection.connect(dsn, row_factory=dict_row)
    await connection.execute("set lock_timeout = '2s'")
    await connection.execute("set statement_timeout = '15s'")
    await connection.execute("set application_name = 'costflow-phase9-shadow-gate-tests'")
    await connection.commit()
    return connection


def test_shadow_migrations_through_035_are_ready(shadow_admin_dsn: str) -> None:
    with _connect(shadow_admin_dsn, autocommit=True) as connection:
        readiness = connection.execute(
            """
            select
              to_regclass('public.business_flow_projection_outputs') is not null,
              to_regprocedure(
                'public.prune_business_diagnostics_events(timestamp with time zone)'
              ) is not null,
              to_regclass('public.file_import_runs') is not null,
              to_regclass('public.business_audit_history') is not null,
              to_regclass('public.business_project_rollup_rows') is not null,
              to_regclass('public.business_project_rollup_outputs') is not null,
              to_regclass('public.business_flow_projection_leaf_rows') is not null,
              to_regclass('public.business_vendor_resolution_rows') is not null,
              to_regclass('public.business_vendor_resolution_outputs') is not null,
              to_regclass('public.business_supplier_rollup_rows') is not null,
              to_regclass('public.business_supplier_rollup_outputs') is not null,
              to_regclass('public.business_change_events') is not null,
              to_regclass('public.business_source_snapshot_manifests') is not null,
              to_regclass('public.business_cutover_runs') is not null,
              to_regclass('public.business_cost_code_projection_scan_outputs') is not null,
              to_regprocedure(
                'public.prune_business_change_events(timestamp with time zone)'
              ) is not null,
              exists(
                select 1 from information_schema.columns
                where table_schema='public'
                  and table_name='business_flow_projection_outputs'
                  and column_name='leaf_rows'
              )
            """
        ).fetchone()
        lifecycle_columns = connection.execute(
            """
            select count(*)
            from information_schema.columns
            where table_schema = 'public' and table_name = 'file_import_runs'
              and column_name in ('apply_claim_id','apply_lease_until','apply_attempt_count')
            """
        ).fetchone()[0]
        job_control_columns = connection.execute(
            """
            select count(*)
            from information_schema.columns
            where table_schema = 'public' and table_name = 'business_compute_jobs'
              and column_name in (
                'cancel_requested_at','cancel_requested_by','cancelled_at',
                'progress_stage','progress_current','progress_total','progress_updated_at'
              )
            """
        ).fetchone()[0]
        ledger_versions = connection.execute(
            """
            select migration_version
            from public.phase9_shadow_migrations
            where migration_version in ('019','021','024','025','026','027','028','030','031','032','033','034','035')
            order by migration_version
            """
        ).fetchall()
        leaf_scope_index = connection.execute(
            """
            select indexdef
            from pg_indexes
            where schemaname = 'public'
              and tablename = 'business_flow_projection_leaf_rows'
              and indexname = 'idx_business_flow_projection_leaf_project_scope'
            """
        ).fetchone()

    assert readiness == (
        True,
        True,
        True,
        True,
        True,
        True,
        True,
        True,
        True,
        True,
        True,
        True,
        True,
        True,
        True,
        True,
        True,
    )
    assert lifecycle_columns == 3
    assert job_control_columns == 7
    assert [row[0] for row in ledger_versions] == [
        "019",
        "021",
        "024",
        "025",
        "026",
        "027",
        "028",
        "030",
        "031",
        "032",
        "033",
        "034",
        "035",
    ]
    assert leaf_scope_index is not None
    normalized_index = " ".join(leaf_scope_index[0].casefold().split())
    assert (
        "using btree (org_id, recognized_project_id, source_key, record_key, row_id)"
        in normalized_index
    )
    assert "where (is_leaf = true)" in normalized_index


def test_historical_031_fingerprint_identity_converges_through_038(
    shadow_admin_dsn: str,
) -> None:
    from scripts.phase9_shadow_gate import discover_migrations

    schema = f"phase9_031_038_{uuid.uuid4().hex}"
    migration_038 = {
        migration.version: migration for migration in discover_migrations()
    }["038"]
    with _connect(shadow_admin_dsn, autocommit=True) as connection:
        try:
            connection.execute(f'create schema "{schema}"')
            connection.execute(
                f"""
                create table "{schema}".business_source_fingerprint_outputs (
                  output_revision bigint primary key,
                  job_id text not null unique,
                  source_key text not null default '',
                  source_batch_id text not null default '',
                  row_count bigint not null default 0
                )
                """
            )
            connection.execute(
                migration_038.sql.replace("public.", f'"{schema}".')
            )
            constraints = connection.execute(
                """
                select contype, pg_get_constraintdef(oid)
                from pg_constraint
                where conrelid=%s::regclass
                order by contype, pg_get_constraintdef(oid)
                """,
                (f"{schema}.business_source_fingerprint_outputs",),
            ).fetchall()
            scope_index = connection.execute(
                """
                select indexdef
                from pg_indexes
                where schemaname=%s
                  and tablename='business_source_fingerprint_outputs'
                  and indexname='idx_business_source_fingerprint_scope_revision'
                """,
                (schema,),
            ).fetchone()
        finally:
            connection.execute(f'drop schema if exists "{schema}" cascade')

    assert ("p", "PRIMARY KEY (job_id)") in constraints
    assert all(
        definition != "PRIMARY KEY (output_revision)"
        for _kind, definition in constraints
    )
    assert scope_index is not None
    assert "(source_key, output_revision)" in scope_index[0]


def test_shadow_mapping_write_role_denies_delete_but_keeps_typed_operations(
    shadow_admin_dsn: str,
) -> None:
    with _connect(shadow_admin_dsn, autocommit=True) as connection:
        privileges = connection.execute(
            """
            select
              has_table_privilege('costflow_business', 'public.cloud_project_mapping', 'SELECT'),
              has_table_privilege('costflow_business', 'public.cloud_project_mapping', 'INSERT'),
              has_table_privilege('costflow_business', 'public.cloud_project_mapping', 'UPDATE'),
              has_table_privilege('costflow_business', 'public.cloud_project_mapping', 'DELETE')
            """
        ).fetchone()
        policies = connection.execute(
            """
            select cmd
            from pg_policies
            where schemaname='public' and tablename='cloud_project_mapping'
              and policyname like 'costflow_business_mapping_%'
            order by cmd
            """
        ).fetchall()
        ledger = connection.execute(
            """
            select migration_version
            from public.phase9_shadow_migrations
            where migration_version='029'
            """
        ).fetchone()

    assert privileges == (True, True, True, False)
    assert [row[0] for row in policies] == ["INSERT", "SELECT", "UPDATE"]
    assert ledger == ("029",)


def test_flow_job_row_lock_and_persisted_output_smoke(
    shadow_dsn: str, shadow_admin_dsn: str
) -> None:
    token = uuid.uuid4().hex
    audit_id = f"shadow-gate-audit-{token}"
    job_id = f"shadow-gate-job-{token}"
    output_revision = uuid.uuid4().int % (2**62) + 1
    holder = contender = None
    try:
        with _connect(shadow_dsn, autocommit=True) as setup:
            setup.execute(
                """
                insert into business_mutations(
                  audit_id,operation_id,diagnostics_id,user_id,entity_key,
                  operation,entity_type,entity_id,base_revision,revision
                ) values (%s,%s,%s,%s,%s,'shadow_gate','flow',%s,0,1)
                """,
                (audit_id, token, token, "shadow-gate", job_id, job_id),
            )
            setup.execute(
                """
                insert into business_compute_jobs(
                  job_id,audit_id,operation_id,diagnostics_id,job_type,status,
                  attempts,max_attempts,not_before,lease_expires_at
                ) values (%s,%s,%s,%s,'rebuild_split_rows','queued',0,3,now(),now()-interval '1 second')
                """,
                (job_id, audit_id, token, token),
            )
        holder = _connect(shadow_dsn)
        contender = _connect(shadow_dsn)
        assert (
            holder.execute(
                "select job_id from business_compute_jobs where job_id=%s for update",
                (job_id,),
            ).fetchone()[0]
            == job_id
        )
        assert (
            contender.execute(
                "select job_id from business_compute_jobs where job_id=%s for update skip locked",
                (job_id,),
            ).fetchone()
            is None
        )
        contender.rollback()
        holder.rollback()

        assert (
            contender.execute(
                "select job_id from business_compute_jobs where job_id=%s for update skip locked",
                (job_id,),
            ).fetchone()[0]
            == job_id
        )
        contender.execute(
            """
            insert into business_flow_projection_outputs(
              output_revision,source_key,source_batch_id,detail_rows,rollup_rows
            ) values (%s,%s,%s,1,1)
            """,
            (output_revision, f"shadow-gate-{token}", token),
        )
        updated = contender.execute(
            """
            update business_compute_jobs
            set status='succeeded', output_revision=%s, finished_at=now()
            where job_id=%s
              and exists (
                select 1 from business_flow_projection_outputs where output_revision=%s
              )
            returning output_revision
            """,
            (output_revision, job_id, output_revision),
        ).fetchone()
        contender.commit()
        assert updated == (output_revision,)
    finally:
        for connection in (contender, holder):
            if connection is not None:
                connection.rollback()
                connection.close()
        with _connect(shadow_admin_dsn, autocommit=True) as cleanup:
            cleanup.execute(
                "delete from business_flow_projection_outputs where output_revision=%s",
                (output_revision,),
            )
            cleanup.execute("delete from business_mutations where audit_id=%s", (audit_id,))


def test_running_compute_job_cancel_is_durable_on_real_postgres(
    shadow_admin_dsn: str,
) -> None:
    from business_api.job_control import PostgresJobRuntimeControl
    from business_api.models import UserContext
    from business_api.postgres_pool import AsyncPostgresPool
    from business_api.postgres_repository import PostgresBusinessRepository

    token = uuid.uuid4().hex
    audit_id = f"shadow-cancel-audit-{token}"
    job_id = f"shadow-cancel-job-{token}"
    lease_token = f"lease-{token}"

    async def exercise() -> None:
        pool = AsyncPostgresPool(shadow_admin_dsn, min_size=1, max_size=3)
        repository = PostgresBusinessRepository(shadow_admin_dsn, connection_pool=pool)
        control = PostgresJobRuntimeControl(pool)
        try:
            response = await repository.cancel_compute_job(
                job_id,
                user=UserContext(user_id="shadow-cancel-owner", role="editor"),
            )
            assert response.status == "running"
            assert response.cancel_requested_at
            assert await control.observe_cancellation(
                {"job_id": job_id, "lease_token": lease_token}
            )
            with _connect(shadow_admin_dsn, autocommit=True) as before_finalize:
                pending = before_finalize.execute(
                    "select status,cancel_requested_at,cancelled_at from business_compute_jobs "
                    "where job_id=%s",
                    (job_id,),
                ).fetchone()
            assert pending[0] == "running"
            assert pending[1] is not None and pending[2] is None
            await control.finalize_cancelled({"job_id": job_id, "lease_token": lease_token})
        finally:
            await pool.close()

    try:
        with _connect(shadow_admin_dsn, autocommit=True) as setup:
            setup.execute(
                """
                insert into business_mutations(
                  audit_id,operation_id,diagnostics_id,user_id,entity_key,
                  operation,entity_type,entity_id,base_revision,revision
                ) values (%s,%s,%s,'shadow-cancel-owner',%s,
                          'shadow_cancel','flow',%s,0,1)
                """,
                (audit_id, token, token, job_id, job_id),
            )
            setup.execute(
                """
                insert into business_compute_jobs(
                  job_id,audit_id,operation_id,diagnostics_id,job_type,status,
                  attempts,max_attempts,not_before,lease_owner,lease_token,
                  lease_expires_at,heartbeat_at,progress_stage
                ) values (%s,%s,%s,%s,'rebuild_split_rows','running',1,3,now(),
                          'shadow-worker',%s,now()+interval '1 minute',now(),'executing')
                """,
                (job_id, audit_id, token, token, lease_token),
            )

        _run_async(exercise())

        with _connect(shadow_admin_dsn, autocommit=True) as verify:
            row = verify.execute(
                """
                select status,cancel_requested_at,cancelled_at,progress_stage,
                       lease_token,output_revision
                from business_compute_jobs where job_id=%s
                """,
                (job_id,),
            ).fetchone()
        assert row[0] == "cancelled"
        assert row[1] is not None and row[2] is not None
        assert row[3] == "cancelled"
        assert row[4] is None
        assert row[5] is None
    finally:
        with _connect(shadow_admin_dsn, autocommit=True) as cleanup:
            cleanup.execute("delete from business_mutations where audit_id=%s", (audit_id,))


def test_import_lifecycle_active_lease_then_expired_reclaim(
    shadow_dsn: str, shadow_admin_dsn: str
) -> None:
    token = uuid.uuid4().hex
    org_id = f"shadow-gate-org-{token}"
    run_id = ""

    async def scenario() -> None:
        nonlocal run_id
        store = PostgresImportLifecycleStore(shadow_dsn, lease_seconds=60)
        preview = await store.persist_preview(
            org_id=org_id,
            user_id="shadow-gate-user",
            actor_session_id="shadow-gate-session",
            import_type="source_transactions",
            project_ids=(),
            idempotency_key=token,
            base_revision=0,
            file_hash=token,
            file_bytes=1,
            parser_version="shadow-gate",
            preview_token=token,
            preview_report={"rows": 1},
            preview_metadata={"gate": True},
            upload_payload=b"x",
            parsed_state={"rows": []},
        )
        run_id = str(preview["run_id"])
        first = await store.claim_confirmation(
            run_id=run_id,
            org_id=org_id,
            user_id="shadow-gate-user",
            token=token,
            base_revision=0,
        )
        with pytest.raises(RuntimeError, match="active apply lease"):
            await store.claim_confirmation(
                run_id=run_id,
                org_id=org_id,
                user_id="shadow-gate-user",
                token=token,
                base_revision=0,
            )
        connection = await _async_connect(shadow_dsn)
        async with connection:
            await connection.execute(
                "update file_import_runs set apply_lease_until=now()-interval '1 second' where run_id=%s",
                (run_id,),
            )
        reclaimed = await store.claim_confirmation(
            run_id=run_id,
            org_id=org_id,
            user_id="shadow-gate-user",
            token=token,
            base_revision=0,
        )
        assert reclaimed["apply_claim_id"] != first["apply_claim_id"]
        assert reclaimed["apply_attempt_count"] == 2

    try:
        _run_async(scenario())
    finally:
        with _connect(shadow_admin_dsn, autocommit=True) as cleanup:
            cleanup.execute("delete from file_import_runs where org_id=%s", (org_id,))


def test_diagnostics_advisory_lock_and_real_prune(shadow_dsn: str, shadow_admin_dsn: str) -> None:
    token = uuid.uuid4().hex
    old_id = f"shadow-gate-old-{token}"
    fresh_id = f"shadow-gate-fresh-{token}"
    lock_key = uuid.uuid4().int % (2**62) + 1
    now = datetime.now(UTC)
    holder = _connect(shadow_dsn, autocommit=True)
    contender = _connect(shadow_dsn)

    try:
        assert holder.execute("select pg_try_advisory_lock(%s)", (lock_key,)).fetchone()[0]
        holder.execute(
            """
            insert into business_diagnostics_events(
              diagnostics_id,event_type,severity,message,created_at
            ) values (%s,'shadow_gate','info','old',%s),(%s,'shadow_gate','info','fresh',%s)
            """,
            (old_id, now - timedelta(days=181), fresh_id, now),
        )
        assert not contender.execute("select pg_try_advisory_lock(%s)", (lock_key,)).fetchone()[0]
        contender.rollback()
        assert holder.execute("select pg_advisory_unlock(%s)", (lock_key,)).fetchone()[0]
        assert contender.execute("select pg_try_advisory_lock(%s)", (lock_key,)).fetchone()[0]
        deleted = contender.execute(
            "select public.prune_business_diagnostics_events(%s)", (now,)
        ).fetchone()[0]
        remaining = contender.execute(
            "select diagnostics_id from business_diagnostics_events where diagnostics_id in (%s,%s)",
            (old_id, fresh_id),
        ).fetchall()
        assert deleted >= 1
        assert remaining == [(fresh_id,)]
        assert contender.execute("select pg_advisory_unlock(%s)", (lock_key,)).fetchone()[0]
        contender.rollback()
    finally:
        try:
            holder.execute("select pg_advisory_unlock(%s)", (lock_key,))
            with _connect(shadow_admin_dsn, autocommit=True) as cleanup:
                cleanup.execute(
                    "delete from business_diagnostics_events where diagnostics_id in (%s,%s)",
                    (old_id, fresh_id),
                )
        finally:
            contender.rollback()
            contender.close()
            holder.close()


def test_durable_missing_only_rerun_is_zero_write(shadow_dsn: str, shadow_admin_dsn: str) -> None:
    from psycopg.rows import dict_row

    source_key = f"shadow-gate-{uuid.uuid4().hex}"
    spec = HistorySpec("audit_log", "business_audit_history", ("id",))
    first_record = HistoryRecord(
        source_name="audit_log",
        target_name="business_audit_history",
        source_key=source_key,
        payload={"value": "first"},
        reference_key="shadow-gate",
        key_amount=Decimal("1.25"),
    )
    changed_record = HistoryRecord(
        source_name="audit_log",
        target_name="business_audit_history",
        source_key=source_key,
        payload={"value": "must-not-overwrite"},
        reference_key="shadow-gate",
        key_amount=Decimal("9.99"),
    )
    connection = _connect(shadow_dsn, row_factory=dict_row)
    try:
        adapter = PostgresDurableTargetAdapter(connection)
        assert adapter.insert_missing(spec, (first_record,)) == 1
        adapter.commit()
        assert adapter.insert_missing(spec, (changed_record,)) == 0
        adapter.commit()
        rows = adapter.fetch_records(spec, (source_key,))
        assert len(rows) == 1
        assert rows[0].payload == {"value": "first"}
        assert rows[0].key_amount == Decimal("1.25")
    finally:
        connection.rollback()
        connection.close()
        with _connect(shadow_admin_dsn, autocommit=True) as cleanup:
            cleanup.execute(
                "delete from business_audit_history where source_key=%s",
                (source_key,),
            )
