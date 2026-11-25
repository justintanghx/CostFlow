"""Real PostgreSQL acceptance for the first typed business mutation slice."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import sys
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest
from fastapi import HTTPException

from business_api.account_security import PostgresAccountSecurityStore
from business_api.app import _require_project_access, _scope_project_payload
from business_api.impact import ImpactGraph
from business_api.models import MutationDryRunRequest, SourceImportRequest, UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import (
    PostgresBusinessRepository,
    _authoritative_json_dump,
    _normalize_authoritative_snapshot,
)
from business_api.repository import MutationRejected, RevisionConflict
from business_api.sessions import PostgresSessionChecker, SessionCheckError

_SHADOW_SCHEMA_RE = re.compile(r"^costflow_lane_a_[0-9a-f]+$")
_RUNTIME_DSN_ENV = "COSTFLOW_TEST_POSTGRES_DSN"
_ADMIN_DSN_ENV = "COSTFLOW_TEST_POSTGRES_ADMIN_DSN"
_TARGET_ENV = "COSTFLOW_TEST_POSTGRES_TARGET"
_TARGET_DATABASES = {"shadow": "costflow_shadow", "staging": "costflow_staging"}
_SOURCE_SCHEDULE_PROFILE = "093_source_schedule"
_SOURCE_SCHEDULE_FILENAME = "093_source_schedule_persistence.sql"
_SOURCE_SCHEDULE_SHA256 = "2ff4760407dd71f849b53b45ae609fb35e035a3794a103e1b6941082ed5c3113"
_SOURCE_SCHEDULE_TABLES = tuple(
    f"business_api_source_schedule_{suffix}" for suffix in ("configs", "heads", "slots")
)


def _schema_scoped_sql(path: str, schema: str) -> str:
    return Path(path).read_text(encoding="utf-8").replace("public.", f'"{schema}".')


def _fixture_projection_migrations(migrations, migration_ceiling):
    """Keep the output-schema ceiling and include its input counter exactly once."""
    migrations = tuple(migrations)
    schedule_candidate = migration_ceiling == _SOURCE_SCHEDULE_PROFILE
    if schedule_candidate:
        migration_ceiling = "092"
    if migration_ceiling not in {*(f"{n:03d}" for n in range(55, 87)), "090", "091", "092"}:
        raise ValueError("fixture migration ceiling is not approved")
    if any(m.version >= "093" and not (schedule_candidate and m.version == "093")
           for m in migrations):
        raise ValueError("fixture catalog contains unapproved migration")
    required_projection = {"019", "025", "026", "027", "028"}
    selected = [migration for migration in migrations
                if migration.version <= migration_ceiling
                and (migration.version in required_projection or migration.version >= "031")]
    if migration_ceiling >= "057":
        if not any(migration.version == "057" for migration in selected):
            raise ValueError("fixture input counter requires migration 057")
        recovery = [migration for migration in migrations if migration.version == "090"]
        if len(recovery) > 1:
            raise ValueError("fixture requires exactly one recovery input migration 090")
        if not recovery:
            # Support the archived discovery catalog that stopped at 086;
            # current catalogs include 090 explicitly and skip this fallback.
            from scripts.phase9_shadow_gate import Migration

            path = Path(__file__).resolve().parents[1] / "business_api/sql/090_recovery_input_revisions.sql"
            sql = path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
            recovery = [Migration(version="090", filename=path.name,
                                  sha256=hashlib.sha256(sql.encode("utf-8")).hexdigest(), sql=sql)]
        if recovery[0] not in selected:
            selected.append(recovery[0])
    # 091 remains an input dependency of the current test code. The dedicated
    # 092 lane adds the journal as well, without changing discover_migrations.
    from business_api.source_contract_schema import migration_contracts
    from scripts.phase9_shadow_gate import Migration

    contracts = migration_contracts(Path(__file__).resolve().parents[1])
    for item in contracts[:2 if migration_ceiling == "092" else 1]:
        version = item["version"]
        present = [m for m in migrations if m.version == version]
        if len(present) > 1:
            raise ValueError(f"fixture requires exactly one source migration {version}")
        if present:
            candidate = present[0]
            if (candidate.filename != item["filename"] or candidate.sha256 != item["ledger_sha256"]
                    or candidate.sql != item["sql"]):
                raise ValueError("fixture source migration identity differs")
        else:
            candidate = Migration(version=version, filename=item["filename"],
                                  sha256=item["ledger_sha256"], sql=item["sql"])
        if candidate not in selected:
            selected.append(candidate)
    if schedule_candidate:
        # Explicit disposable-only profile. Do not expand discovery or the
        # separately reviewed production 091/092 migration contract.
        path = Path(__file__).resolve().parents[1] / "business_api/sql" / _SOURCE_SCHEDULE_FILENAME
        sql = path.read_bytes().decode("utf-8").replace("\r\n", "\n")
        if "\r" in sql or hashlib.sha256(sql.encode()).hexdigest() != _SOURCE_SCHEDULE_SHA256:
            raise ValueError("fixture schedule migration identity differs")
        candidate = Migration(version="093", filename=_SOURCE_SCHEDULE_FILENAME,
                              sha256=_SOURCE_SCHEDULE_SHA256, sql=sql)
        present = [m for m in migrations if m.version == "093"]
        if len(present) > 1:
            raise ValueError("fixture requires exactly one schedule migration 093")
        if present:
            if (present[0].filename, present[0].sha256, present[0].sql) != (
                    candidate.filename, candidate.sha256, candidate.sql):
                raise ValueError("fixture schedule migration identity differs")
            candidate = present[0]
        selected.append(candidate)
    return tuple(sorted(selected, key=lambda migration: migration.version))


def _fixture_092_existing_role_revoke(sql, existing_roles):
    """Only omit revocation from absent platform roles in disposable fixtures."""
    original = "revoke all on public.business_source_contract_rebuilds from anon, authenticated, service_role;"
    if sql.count(original) != 1:
        raise ValueError("092 fixture requires exactly one canonical platform-role revoke")
    roles = [role for role in ("anon", "authenticated", "service_role") if role in existing_roles]
    replacement = ("revoke all on public.business_source_contract_rebuilds from " + ", ".join(roles) + ";"
                   if roles else "")
    return sql.replace(original, replacement)


def _fixture_093_existing_role_revoke(sql, existing_roles):
    """Preserve candidate DDL, omitting only roles absent in the isolated DB."""
    prefix = ("revoke all on public.business_api_source_schedule_configs,\n"
              "  public.business_api_source_schedule_heads,public.business_api_source_schedule_slots\n"
              "  from ")
    original = prefix + "anon,authenticated,service_role;"
    if sql.count(original) != 1:
        raise ValueError("093 fixture requires exactly one canonical platform-role revoke")
    roles = [role for role in ("anon", "authenticated", "service_role") if role in existing_roles]
    replacement = prefix + ",".join(roles) + ";" if roles else ""
    return sql.replace(original, replacement)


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


def _postgres_test_target(
    dsn: str, schema: str = "", *, expected_database: str | None = None
) -> tuple[str, bool]:
    expected_database = expected_database or _expected_target_database()
    parsed = urlsplit(dsn)
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise ValueError("COSTFLOW_TEST_POSTGRES_DSN must be a PostgreSQL URL")
    if unquote(parsed.path) != f"/{expected_database}":
        raise ValueError(f"COSTFLOW_TEST_POSTGRES_DSN must target {expected_database}")
    if schema and not _SHADOW_SCHEMA_RE.fullmatch(schema):
        raise ValueError("COSTFLOW_TEST_POSTGRES_SCHEMA is not an approved lane A schema")
    return (schema or f"costflow_lane_a_{uuid.uuid4().hex}", bool(schema))


def test_project_read_payload_is_limited_to_authenticated_scope() -> None:
    payload = {
        "rows": [
            {"row_key": "project-1", "values": {"project_id": "project-1"}},
            {"row_key": "project-2", "values": {"project_id": "project-2"}},
        ],
        "entity_revisions": {"project-1": 2, "project-2": 4},
    }
    scoped = _scope_project_payload(
        payload,
        UserContext(user_id="user-1", role="editor", project_ids=["project-1"]),
    )
    assert [row["row_key"] for row in scoped["rows"]] == ["project-1", "project-2"]
    assert scoped["entity_revisions"] == {"project-1": 2, "project-2": 4}


@pytest.mark.parametrize(
    ("target", "database"), (("shadow", "costflow_shadow"), ("staging", "costflow_staging"))
)
def test_postgres_target_allowlist_accepts_expected_database_and_rejects_mismatch(
    target: str, database: str
) -> None:
    assert _expected_target_database(target) == database
    with pytest.raises(ValueError, match=database):
        _postgres_test_target(
            "postgresql://user:pass@localhost/costflow_production", expected_database=database
        )
    with pytest.raises(ValueError, match="approved lane A schema"):
        _postgres_test_target(
            f"postgresql://user:pass@localhost/{database}", "public", expected_database=database
        )
    assert _postgres_test_target(
        f"postgresql://user:pass@localhost/{database}",
        "costflow_lane_a_abcdef",
        expected_database=database,
    ) == ("costflow_lane_a_abcdef", True)


def test_postgres_target_allowlist_rejects_unknown_target() -> None:
    with pytest.raises(ValueError, match="shadow or staging"):
        _expected_target_database("production")


def test_authoritative_json_dump_normalizes_postgres_scalars() -> None:
    encoded = _authoritative_json_dump(
        {"amount": Decimal("1.25"), "at": datetime(2026, 7, 12, tzinfo=UTC), "id": uuid.UUID(int=1)}
    )

    assert (
        encoded
        == '{"amount":"1.25","at":"2026-07-12T00:00:00+00:00","id":"00000000-0000-0000-0000-000000000001"}'
    )
    assert _normalize_authoritative_snapshot(
        {"amount": Decimal("1.25"), "at": datetime(2026, 7, 12, tzinfo=UTC), "id": uuid.UUID(int=1)}
    ) == {
        "amount": "1.25",
        "at": "2026-07-12T00:00:00+00:00",
        "id": "00000000-0000-0000-0000-000000000001",
    }


def test_release_record_and_api_preserve_postgres_float_bytes(postgres_dsn):
    import json

    import psycopg

    from costflow.services.business_collections import configure_record_encoding

    query = "SELECT row_to_json(r)::text FROM (VALUES (%s::float8)) r(value)"
    value = 1783522775.638101
    with psycopg.connect(postgres_dsn) as db:
        db.execute("SET LOCAL extra_float_digits = 0")
        lossy, = db.execute(query, (value,)).fetchone()
        configure_record_encoding(db)
        exact, = db.execute(query, (value,)).fetchone()
        assert json.loads(lossy)["value"] != value
        assert json.loads(exact)["value"] == value


def test_postgres_source_import_and_readback_inherit_usd(postgres_dsn: str) -> None:
    response = _run_async(_assert_postgres_usd_source_import(postgres_dsn))
    assert response.rows_imported == 1

    provider = PostgresReadModelProvider(postgres_dsn)
    try:
        payload = provider.source_transactions(source_keys=("ramp",))
    finally:
        provider.close()
    assert payload["base_currency"] == "USD"
    assert payload["rows"][0]["raw_json"]["currency"] == "USD"


def test_postgres_source_import_queues_global_vendor_repair_only(postgres_dsn: str) -> None:
    response = _run_async(_assert_postgres_global_vendor_repair_scope(postgres_dsn))
    scoped = {
        "source_records": [
            {"source_key": "speed_lark", "record_key": "speed_lark:request:scope-1"}
        ]
    }

    assert next(
        job for job in response.queued_jobs if job.job_type == "rebuild_vendor_resolution"
    ).request_scope == {"source_records": []}
    assert all(
        job.request_scope == scoped
        for job in response.queued_jobs
        if job.job_type != "rebuild_vendor_resolution"
    )


async def _assert_postgres_global_vendor_repair_scope(postgres_dsn: str):
    repository = PostgresBusinessRepository(postgres_dsn)
    try:
        return await repository.import_source(
            SourceImportRequest(
                source_kind="source_rows",
                source_key="speed_lark",
                base_revision=0,
                client_import_id="global-vendor-repair-scope",
                idempotency_key="global-vendor-repair-scope",
                rows=[
                    {
                        "record_key": "speed_lark:request:scope-1",
                        "request_no": "scope-1",
                    }
                ],
            ),
            user=UserContext(user_id="user-1", org_id="local"),
            impact=ImpactGraph().resolve("import", "source_rows"),
            operation_id="global-vendor-repair-operation",
            diagnostics_id="global-vendor-repair-diagnostic",
        )
    finally:
        await repository._pool.close()


def test_postgres_unchanged_ramp_refresh_updates_time_without_business_jobs(postgres_dsn):
    _run_async(_assert_postgres_usd_source_import(postgres_dsn, reimport=True))


async def _assert_postgres_usd_source_import(postgres_dsn: str, *, reimport=False):
    repository = PostgresBusinessRepository(postgres_dsn)
    try:
        request = SourceImportRequest(
            source_kind="source_rows",
            source_key="ramp",
            base_revision=0,
            client_import_id="usd-authority-real-pg",
            import_mode="snapshot",
            form_key="other_ramp",
            snapshot_mode="complete_form",
            identity_version="ramp.identity.v2",
            rows=[
                {
                    "record_key": "ramp:provisional:must-not-be-trusted",
                    "amount": "12.50",
                    "transaction_parent_hash": "a" * 64,
                    "canonical_fingerprint": "b" * 64,
                    "canonical_content_hash": "c" * 64,
                    "raw_row_hash": "d" * 64,
                    "canonical_fields": {
                        "transaction_date": "2026-07-19",
                        "project": "Project",
                        "merchant_name": "Vendor",
                        "user": "User",
                        "card_last_4": "1234",
                        "memo": "Memo",
                        "category": "Category",
                        "cost_code_id": "cc-id",
                        "cost_code": "01-100",
                        "amount": "12.50",
                    },
                }
            ],
        )
        preview = await repository.preview_source_import(
            source_key="ramp",
            import_mode="snapshot",
            incoming_rows=tuple(dict(row) for row in request.rows),
            form_key="other_ramp",
        )
        request = request.model_copy(
            update={"reconciliation_plan_hash": preview["reconciliation_plan_hash"]}
        )
        response = await repository.import_source(
            request,
            user=UserContext(user_id="user-1", org_id="local"),
            impact=ImpactGraph().resolve("import", "source_rows"),
            operation_id="usd-authority-op",
            diagnostics_id="usd-authority-diagnostic",
        )
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "select raw_json from source_transactions "
                    "where source_key='ramp' and record_key=%s",
                    (f"ramp:txn:{'a' * 64}:line:{'b' * 64}:occ:1",),
                )
                assert (await cur.fetchone())["raw_json"]["currency"] == "USD"
        if reimport:
            preview = await repository.preview_source_import(
                source_key="ramp", import_mode="snapshot",
                incoming_rows=tuple(dict(row) for row in request.rows), form_key="other_ramp",
            )
            unchanged = request.model_copy(update={
                "base_revision": response.revision,
                "client_import_id": "second-successful-refresh",
                "idempotency_key": "second-successful-refresh",
                "reconciliation_plan_hash": preview["reconciliation_plan_hash"],
            })
            repeated = await repository.import_source(
                unchanged, user=UserContext(user_id="user-1", org_id="local"),
                impact=ImpactGraph().resolve("import", "source_rows"),
                operation_id="second-refresh-op", diagnostics_id="second-refresh-diag",
            )
            assert repeated.business_changed is False
            assert repeated.revision == response.revision
            assert repeated.queued_jobs == []
            assert repeated.source_meta.updated_at > response.source_meta.updated_at
            async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
                event = await (await conn.execute(
                    "select entity_type,authoritative_result from business_change_events "
                    "where operation_id='second-refresh-op'"
                )).fetchone()
                assert event["entity_type"] == "source_metadata"
                assert event["authoritative_result"]["source_meta"]["updated_at"] == repeated.source_meta.updated_at
                assert event["authoritative_result"]["source_meta"]["revision"] == 2
        return response
    finally:
        await repository._pool.close()


def test_postgres_ramp_idempotent_replay_returns_original_receipt(
    postgres_dsn: str,
) -> None:
    _run_async(_assert_postgres_ramp_idempotent_receipt(postgres_dsn))


async def _assert_postgres_ramp_idempotent_receipt(postgres_dsn: str) -> None:
    from psycopg import AsyncConnection
    from psycopg.rows import dict_row

    repository = PostgresBusinessRepository(postgres_dsn)
    idempotency_key = "ramp-receipt-idempotency"
    request = SourceImportRequest(
        source_kind="source_rows",
        source_key="ramp",
        source_detail="first-ramp.xlsx",
        base_revision=0,
        client_import_id=idempotency_key,
        idempotency_key=idempotency_key,
        import_mode="snapshot",
        form_key="other_ramp",
        snapshot_mode="complete_form",
        identity_version="ramp.identity.v2",
        rows=[
            {
                "record_key": "ramp:provisional:idempotent-receipt",
                "amount": "18.50",
                "transaction_parent_hash": "1" * 64,
                "canonical_fingerprint": "2" * 64,
                "canonical_content_hash": "3" * 64,
                "raw_row_hash": "4" * 64,
                "canonical_fields": {
                    "transaction_date": "2026-09-03",
                    "project": "Project",
                    "merchant_name": "Vendor",
                    "user": "User",
                    "card_last_4": "1234",
                    "memo": "Memo",
                    "category": "Category",
                    "cost_code_id": "cc-id",
                    "cost_code": "01-100",
                    "amount": "18.50",
                },
            }
        ],
    )
    try:
        preview = await repository.preview_source_import(
            source_key="ramp",
            import_mode="snapshot",
            incoming_rows=tuple(dict(row) for row in request.rows),
            form_key="other_ramp",
        )
        request = request.model_copy(
            update={"reconciliation_plan_hash": preview["reconciliation_plan_hash"]}
        )
        first = await repository.import_source(
            request,
            user=UserContext(user_id="ramp-idempotency-user", org_id="local"),
            impact=ImpactGraph().resolve("import", "source_rows"),
            operation_id="ramp-idempotency-first-op",
            diagnostics_id="ramp-idempotency-first-diag",
        )
        first_receipt = first.model_dump(mode="json")
        revision_before_late_replay = await repository.source_revision(
            source_kind="source_rows",
            source_key="ramp",
        )
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """update business_compute_jobs
                    set status='cancelled', project_ids='["late-ramp-project"]'::jsonb
                    where source_batch_id=%s""",
                    (first.source_batch_id,),
                )
                await cur.execute(
                    """update business_source_metadata
                    set updated_at=updated_at+1000,
                        detail='later ramp metadata',
                        excel_path='later-ramp.xlsx'
                    where source_key='ramp'"""
                )

        replay = await repository.import_source(
            request,
            user=UserContext(user_id="ramp-idempotency-user", org_id="local"),
            impact=ImpactGraph().resolve("import", "source_rows"),
            operation_id="ramp-idempotency-retry-op",
            diagnostics_id="ramp-idempotency-retry-diag",
        )
        assert replay.model_dump(mode="json") == first_receipt
        assert replay.ramp_reconciliation == first.ramp_reconciliation
        assert replay.authoritative_readback == first.authoritative_readback
        assert (
            await repository.source_revision(
                source_kind="source_rows",
                source_key="ramp",
            )
            == revision_before_late_replay
        )
    finally:
        await repository._pool.close()


@pytest.fixture
def postgres_dsn(request):
    from scripts.phase9_shadow_gate import discover_migrations

    fixture_profile = getattr(request, "param", "077")
    migration_ceiling = "092" if fixture_profile == _SOURCE_SCHEDULE_PROFILE else fixture_profile
    production_occ = migration_ceiling in {"production_occ", "060_production_occ", "086_production_occ"}
    if production_occ:
        migration_ceiling = "077" if migration_ceiling == "production_occ" else migration_ceiling.split("_", 1)[0]
    assert migration_ceiling in {"055", "056", "057", "058", "059", "060", "061", "062", "063", "064", "065", "066", "067", "068", "069", "070", "071", "072", "073", "074", "075", "076", "077", "078", "079", "080", "081", "082", "083", "084", "085", "086", "091", "092"}
    base_dsn = os.environ.get(_RUNTIME_DSN_ENV)
    if not base_dsn:
        pytest.skip(f"{_RUNTIME_DSN_ENV} is required for real PostgreSQL acceptance")
    admin_dsn = os.environ.get(_ADMIN_DSN_ENV)
    if not admin_dsn:
        pytest.fail(f"{_ADMIN_DSN_ENV} is required for isolated schema setup and cleanup")
    if admin_dsn == base_dsn:
        pytest.fail("runtime and admin PostgreSQL bindings must be distinct")
    expected_database = _expected_target_database()
    schema, precreated_schema = _postgres_test_target(
        base_dsn,
        os.environ.get("COSTFLOW_TEST_POSTGRES_SCHEMA", "").strip(),
        expected_database=expected_database,
    )
    from psycopg import Connection, conninfo

    admin = Connection.connect(admin_dsn, autocommit=True)
    try:
        current_database = admin.execute("select current_database()").fetchone()[0]
        if current_database != expected_database:
            raise RuntimeError(f"connected PostgreSQL database is not {expected_database}")
        if admin.execute("select current_user = 'costflow_business'").fetchone()[0]:
            raise RuntimeError("admin PostgreSQL binding must not use costflow_business")
        admin.execute("set lock_timeout = '2s'")
        admin.execute("set statement_timeout = '15s'")
        admin.execute("set application_name = 'costflow-lane-a-tests'")
        if migration_ceiling == "092":
            roles = {r[0] for r in admin.execute("select rolname from pg_roles where rolname=any(%s)",
                     (["anon", "authenticated", "service_role"],))}
        if not precreated_schema:
            admin.execute(f'create schema "{schema}"')
        admin_schema_dsn = conninfo.make_conninfo(admin_dsn, options=f"-c search_path={schema}")
        with Connection.connect(admin_schema_dsn) as conn:
            conn.execute("set lock_timeout = '2s'")
            conn.execute("set statement_timeout = '15s'")
            conn.execute("set application_name = 'costflow-lane-a-tests'")
            conn.execute(Path("business_api/sql/001_phase1_schema.sql").read_text(encoding="utf-8"))
            conn.execute(
                Path("business_api/sql/003_data_source_meta.sql").read_text(encoding="utf-8")
            )
            conn.execute(
                Path("business_api/sql/007_source_row_imports.sql").read_text(encoding="utf-8")
            )
            conn.execute(
                Path("business_api/sql/010_business_mutation_write_contract.sql").read_text(
                    encoding="utf-8"
                )
            )
            conn.execute(
                """
                create table cloud_project_master(
                    org_id text not null, project_id text not null, project_number text default '', project_name text default '',
                    raw_json jsonb not null default '{}'::jsonb, revision integer not null default 0,
                    updated_at timestamptz, deleted_at timestamptz, is_deleted integer not null default 0,
                    primary key(org_id, project_id)
                );
                create table cloud_vendor_master(
                    org_id text not null, vendor_id text not null, vendor_number text default '', vendor_name text default '',
                    normalized_vendor_name text default '', raw_json jsonb not null default '{}'::jsonb,
                    source text default '', created_at timestamptz,
                    scope_of_work text default '', revision integer not null default 0, updated_at timestamptz,
                    deleted_at timestamptz, is_deleted integer not null default 0, primary key(org_id, vendor_id)
                );
                create table cloud_project_profile(
                    org_id text not null, project_id text not null, project_type text, cost_owner text,
                    latest_progress text, area_type text, house_type text, construction_type text, zone text,
                    occupancy_group text, plot_area numeric, floor_count numeric, main_living_area numeric,
                    main_floor_1_area numeric, main_floor_2_area numeric, main_floor_3_area numeric,
                    main_garage_area numeric, main_porch_area numeric, main_balcony_deck_area numeric,
                    main_exterior_wall_area numeric, main_roof_area numeric, adu_living_area numeric,
                    adu_garage_area numeric, adu_porch_area numeric, adu_balcony_deck_area numeric,
                    adu_exterior_wall_area numeric, adu_roof_area numeric, show_in_cost_summary text,
                    created_at timestamptz, updated_at timestamptz, revision integer not null default 0,
                    is_deleted integer not null default 0, deleted_at timestamptz,
                    raw_json text, content_hash text,
                    primary key(org_id, project_id)
                );
                create table cloud_worker_master(
                    id text primary key,org_id text not null,worker_name text not null,labor_trade text,
                    day_rate double precision,hour_rate double precision,scope_cost_code text,
                    raw_json text,created_at text,updated_at text,revision integer not null default 1,
                    is_deleted integer not null default 0,deleted_at text
                );
                create table cloud_project_mapping(
                    org_id text not null,source_project_token text not null,project_id text,
                    mapping_state text,mapping_method text,confidence real,flow_count integer not null default 0,
                    split_amount_total real,created_at text,updated_at text,revision integer not null default 1,
                    is_deleted integer not null default 0,deleted_at text,raw_json text,
                    primary key(org_id,source_project_token)
                );
                create table cloud_sessions(
                    session_id text primary key, user_id text not null, revoked_at timestamptz
                );
                -- Retained desktop/cloud schema from costflow/db.py.
                create table cloud_user_column_preferences(
                    org_id text not null,user_id text not null,view_key text not null,
                    preferences_json text,created_at text,updated_at text,
                    revision integer not null default 1,is_deleted integer not null default 0,
                    deleted_at text,raw_json text,primary key(org_id,user_id,view_key)
                );
                create table cloud_project_cost_overrides(org_id text,project_id text,field_key text,override_value text,default_value_at_edit text,reason text,created_at text,updated_at text,revision integer default 0,is_deleted integer default 0,deleted_at text,raw_json text,primary key(org_id,project_id,field_key));
                create table cloud_custom_columns(org_id text,view_key text,column_key text,label text,value_type text,order_index integer,created_by text,is_fixed integer default 0,created_at text,updated_at text,revision integer default 0,is_deleted integer default 0,deleted_at text,raw_json text,primary key(org_id,view_key,column_key));
                create table cloud_custom_cell_values(org_id text,view_key text,row_key text,column_key text,value text,created_at text,updated_at text,revision integer default 0,is_deleted integer default 0,deleted_at text,raw_json text,primary key(org_id,view_key,row_key,column_key));
                create table cloud_project_budget_versions(
                    org_id text not null, project_id text not null, version_id text not null,
                    imported_at text, imported_by text, budget_amount real, source_file_name text,
                    source_sheet_name text, header_row_number integer, summary_row_index integer not null default -1,
                    summary_row_manual integer not null default 0, original_columns_json text,
                    snapshot_json text, column_label_map_json text, recognized_json text,
                    is_current integer not null default 1, created_at text, updated_at text,
                    revision integer not null default 1, is_deleted integer not null default 0,
                    deleted_at text, raw_json text, primary key(org_id,project_id,version_id)
                );
                create table cloud_project_budget_tabs(
                    org_id text not null, project_id text not null, tab_alias text,
                    tab_order integer not null default 0, is_deleted integer not null default 0,
                    deleted_at text, created_at text, updated_at text,
                    revision integer not null default 1, primary key(org_id,project_id)
                );
                -- Existing production table from admin_service/cloud_sync_user_data.sql.
                create table cloud_budget_rows(
                    id text primary key,org_id text not null,project_id text not null,
                    scope_cost_code text not null,item text,description text,
                    quantity double precision,unit text,unit_price double precision,
                    budget_amount double precision,remark text,import_batch_id text,
                    created_at text,updated_at text,revision integer not null default 1,
                    is_deleted integer not null default 0,deleted_at text,raw_json text
                );
                -- Existing permission-rule schema from costflow/db.py migration.
                create table cloud_permission_rules(
                    id text primary key,org_id text not null,subject_type text not null default 'user',
                    subject_id text not null,scope_type text not null default 'global',scope_value text,
                    action text not null,effect text not null default 'allow',created_at text,updated_at text,
                    revision integer not null default 1,is_deleted integer not null default 0,
                    deleted_at text,raw_json text
                );
                create table cloud_cost_code_dict(
                    org_id text not null, code text not null, description text,
                    desc_zh text, scope_en text, scope_zh text,
                    level integer not null default 3, sort_index integer not null default 0,
                    source text, created_at text, updated_at text,
                    revision integer not null default 1, is_deleted integer not null default 0,
                    deleted_at text, raw_json text, primary key(org_id, code)
                );
                create table cloud_cost_code_overrides(
                    org_id text not null, project_id text not null, cost_code text not null,
                    field_key text not null, override_value text, default_value_at_edit text,
                    reason text, created_at text, updated_at text,
                    revision integer not null default 1, is_deleted integer not null default 0,
                    deleted_at text, raw_json text,
                    primary key(org_id, project_id, cost_code, field_key)
                );
                create table cloud_off_process_cost(
                    id text primary key, org_id text, project_name text, cost_code text,
                    amount text, cost_item text, cost_desc text, vendor_id text, payee text,
                    pay_date text, include_in_dynamic text, project_id text, created_at text,
                    updated_at text, revision integer not null default 1,
                    is_deleted integer not null default 0, deleted_at text, raw_json text
                );
                create function cf_reject_stale_write() returns trigger
                language plpgsql as $$
                begin
                  if new.revision is not null and old.revision is not null
                     and new.revision <= old.revision then
                    raise exception 'stale write (occ): table=% key has revision %, incoming %',
                      tg_table_name, old.revision, new.revision
                      using errcode = 'check_violation';
                  end if;
                  return new;
                end;
                $$;
                create table cloud_contract_ledger(
                    id text primary key, org_id text not null, contract_no text,
                    contract_name text, vendor_id text, vendor_name text,
                    contract_amount double precision, payment_terms text, signed_date text,
                    remark text, contract_plan_no text, contract_plan_name text,
                    project_id text, contract_type text, contract_status text,
                    contract_kind text, attachment_url text, created_at text, updated_at text,
                    revision integer not null default 1, is_deleted integer not null default 0,
                    deleted_at text, raw_json text, contracting_method text, award_status text,
                    preview_url text, download_url text, content_hash text
                );
                create table cloud_contract_ledger_lines(
                    id text primary key, org_id text not null, contract_id text not null,
                    scope_cost_code text, split_amount double precision, created_at text,
                    updated_at text, revision integer not null default 1,
                    is_deleted integer not null default 0, deleted_at text, raw_json text,
                    project_id text, content_hash text
                );
                create table cloud_contract_row_overrides(
                    org_id text not null, row_id text not null, contract_ids_json text,
                    created_at text, updated_at text, revision integer not null default 1,
                    is_deleted integer not null default 0, deleted_at text, raw_json text,
                    content_hash text,
                    primary key(org_id,row_id)
                );
                create table cell_state(
                    record_id bigint not null, "column" text not null, value text,
                    source text not null default 'user', updated_at double precision not null,
                    is_user_modified integer not null default 0, content_hash text,
                    org_id text not null default 'local', revision bigint not null default 1,
                    is_deleted integer not null default 0, deleted_at timestamptz, raw_json text,
                    primary key(record_id, "column")
                );
                create trigger cf_reject_stale_write before update
                  on cloud_contract_ledger for each row
                  execute function cf_reject_stale_write();
                create trigger cf_reject_stale_write before update
                  on cloud_contract_ledger_lines for each row
                  execute function cf_reject_stale_write();
                insert into cloud_project_master(org_id, project_id) values ('local', 'project-1');
                insert into cloud_vendor_master(org_id, vendor_id, vendor_name) values ('local', 'vendor-1', 'Acme');
                insert into cloud_sessions(session_id, user_id) values
                  ('session-1', 'user-1'),
                  ('session-other', 'user-1');
                """
            )
            # Retained cutover tables predate the numbered business migrations.
            # Use their checked-in definitions so the schema-matrix Gate checks
            # the same baseline inside this disposable schema, never public.
            for source_path, tables in (
                ("admin_service/cloud_sync_user_data.sql", (
                    "cloud_budget_import_batches", "cloud_filter_synonyms", "cloud_report_versions")),
                ("costflow/db.py", ("cloud_vendor_mapping",)),
            ):
                definitions = Path(source_path).read_text(encoding="utf-8")
                for table in tables:
                    match = re.search(r"create table if not exists (?:public\.)?" + table
                                      + r"\s*\(.*?\n\s*\);", definitions, re.IGNORECASE | re.DOTALL)
                    assert match is not None, f"missing retained schema definition: {table}"
                    conn.execute(match.group().replace("public.", f'"{schema}".'))
            conn.execute(
                _schema_scoped_sql("business_api/sql/008_phase9_import_compat_columns.sql", schema)
            )
            conn.execute(
                _schema_scoped_sql("business_api/sql/009_phase9_business_role_rls.sql", schema)
            )
            conn.execute(
                _schema_scoped_sql("business_api/sql/013_project_profile_typed_write.sql", schema)
            )
            conn.execute(_schema_scoped_sql("business_api/sql/015_auth_security_state.sql", schema))
            conn.execute(_schema_scoped_sql("business_api/sql/016_master_typed_write.sql", schema))
            conn.execute(
                _schema_scoped_sql("business_api/sql/017_budget_custom_typed_write.sql", schema)
            )
            # The 090 input counter is orthogonal to the output-schema ceiling.
            # Add it once after 057 even in old output compatibility lanes. This
            # does not claim runtime support for every historical full schema.
            selection = _SOURCE_SCHEDULE_PROFILE if fixture_profile == _SOURCE_SCHEDULE_PROFILE else migration_ceiling
            for migration in _fixture_projection_migrations(discover_migrations(), selection):
                migration_sql = migration.sql
                if migration.version == "092":
                    migration_sql = _fixture_092_existing_role_revoke(migration_sql, roles)
                if migration.version == "093":
                    migration_sql = _fixture_093_existing_role_revoke(migration_sql, roles)
                scoped_sql = migration_sql.replace("public.", f'"{schema}".')
                # Migration 039 checks policy existence in pg_policies.
                # Its catalog predicate must refer to this isolated schema,
                # otherwise a public policy can suppress the required RLS rule.
                scoped_sql = scoped_sql.replace("schemaname='public'", f"schemaname='{schema}'")
                conn.execute(scoped_sql)
            # The retained sync schema has this nullable recovery/readback field.
            # Migration 008 predates creation of split_rows in isolated fixtures.
            conn.execute("alter table split_rows add column if not exists content_hash text")
            if migration_ceiling == "092":
                conn.execute((Path(__file__).parent / "fixtures" /
                              "source_contract_rebuild_production_inputs.sql").read_text(encoding="utf-8"))
            assert conn.execute("select exists(select 1 from pg_policies where schemaname=%s "
                                "and tablename='business_contract_attribution_rows' "
                                "and policyname='costflow_business_contract_attribution')", (schema,)).fetchone()[0]
            if production_occ:
                from psycopg import sql

                hardening = Path("admin_service/sync_hardening.sql").read_text(encoding="utf-8")
                function = hardening.split("create or replace function public.cf_reject_stale_write()", 1)[1].split("$fn$;", 1)[0]
                conn.execute("create or replace function cf_reject_stale_write()" + function + "$fn$;")
                tables = hardening.split("handshake_tbls text[] := array[", 1)[1].split("];", 1)[0]
                for table in re.findall(r"'([a-z_]+)'", tables):
                    if conn.execute("select to_regclass(%s)", (table,)).fetchone()[0] is not None:
                        conn.execute(sql.SQL("create or replace trigger cf_reject_stale_write before update on {} "
                                             "for each row execute function cf_reject_stale_write()").format(sql.Identifier(table)))
        admin.execute(f'grant usage on schema "{schema}" to costflow_business')
        if migration_ceiling == "092":
            from psycopg import sql
            tables = admin.execute("select tablename from pg_tables where schemaname=%s "
                                   "and tablename<>all(%s)",
                                   (schema, ["business_source_contract_rebuilds", *_SOURCE_SCHEDULE_TABLES]))
            for (table,) in tables.fetchall():
                admin.execute(sql.SQL("grant select, insert, update on {}.{} to costflow_business")
                              .format(sql.Identifier(schema), sql.Identifier(table)))
        else:
            admin.execute(f'grant select, insert, update on all tables in schema "{schema}" to costflow_business')
        if migration_ceiling >= "056":
            admin.execute(f'revoke insert, update, delete on "{schema}".business_retired_worker_master from costflow_business')
            for table in ("business_supplier_retirement", "business_supplier_retirement_links", "business_retained_flow_recognition"):
                admin.execute(f'revoke update, delete on "{schema}".{table} from costflow_business')
        if migration_ceiling >= "066":
            for table in ("business_project_financial_versions", "business_project_financial_publications"):
                admin.execute(f'revoke update, delete on "{schema}".{table} from costflow_business')
        if migration_ceiling >= "068":
            admin.execute(f'revoke update, delete on "{schema}".business_project_financial_seals from costflow_business')
        if migration_ceiling >= "069":
            admin.execute(f'revoke update, delete on "{schema}".business_project_financial_presentations from costflow_business')
        admin.execute(
            f'grant usage, select on all sequences in schema "{schema}" to costflow_business'
        )
        admin.execute(f'grant execute on all functions in schema "{schema}" to costflow_business')
        # Retained project-directory baseline is outside numbered migrations.
        # Keep its real FK/RLS/ACL contract; never replace it with an empty view.
        path = Path(__file__).parent / "fixtures" / "project_directory_production.sql"
        original = path.read_bytes()
        assert hashlib.sha256(original).hexdigest() == (
            "5dfe2b6a2fe28d37af3e19c5550f7c52d30ddff9989bf00b363f575e80694ac5"
        )
        ddl = original.decode().replace("public.", f'"{schema}".')
        roles = {row[0] for row in admin.execute(
            "select rolname from pg_roles where rolname=any(%s)",
            (["anon", "authenticated", "service_role"],),
        )}
        for role in ("anon", "authenticated", "service_role"):
            if role not in roles:
                # A missing role has no privilege to revoke; never create it globally.
                ddl = ddl.replace("," + role, "")
        admin.execute(ddl)
        dsn = conninfo.make_conninfo(base_dsn, options=f"-c search_path={schema}")
        with Connection.connect(dsn) as runtime:
            if runtime.execute("select current_user").fetchone()[0] != "costflow_business":
                raise RuntimeError("runtime PostgreSQL binding must use costflow_business")
            if migration_ceiling == "092":
                from psycopg.rows import dict_row

                from business_api.source_contract_schema import (
                    schema_readback_sql,
                    validate_schema_readback,
                )
                with runtime.cursor(row_factory=dict_row) as cur:
                    cur.execute(schema_readback_sql().replace("public.", f'"{schema}".'))
                    checks = cur.fetchone()
                    cur.execute("select prosrc from pg_proc where oid=to_regprocedure(%s)",
                                (f'"{schema}".protect_source_contract_recovery()',))
                    body = cur.fetchone()
                    validate_schema_readback(checks, trigger_body=body["prosrc"],
                                             root=Path(__file__).resolve().parents[1])
        yield dsn
    finally:
        # Test-only handoff option for an isolated synthetic database. Keep the
        # fixture's original cleanup default and all target/role guards intact.
        if not precreated_schema and os.environ.get("COSTFLOW_TEST_RETAIN_SCHEMAS") != "1":
            admin.execute(f'drop schema if exists "{schema}" cascade')
        admin.close()


def test_project_profile_roundtrip_and_logout_are_cloud_authoritative(postgres_dsn: str) -> None:
    _run_async(_assert_project_profile_roundtrip_and_logout(postgres_dsn))


async def _assert_project_profile_roundtrip_and_logout(postgres_dsn: str) -> None:
    repository = PostgresBusinessRepository(postgres_dsn)
    try:
        user = UserContext(user_id="user-1", role="editor", project_ids=["project-1"])
        body = MutationDryRunRequest(
            operation="upsert",
            entity_type="project_profile",
            entity_id="project-1",
            base_revision=0,
            payload={"field_key": "project_type", "new_value": "Residential"},
            client_mutation_id="mutation-1",
            actor_session_id="session-1",
            idempotency_key="mutation-1",
        )
        response = await repository.commit_mutation(
            body,
            user=user,
            impact=ImpactGraph().resolve("upsert", "project_profile"),
            operation_id="operation-1",
            diagnostics_id="diagnostics-1",
        )
        assert response.revision == 1
        assert response.authoritative["project_id"] == "project-1"
        assert response.authoritative["project_type"] == "Residential"
        assert response.authoritative["authoritative_revision"] == 1

        second_body = body.model_copy(
            update={
                "base_revision": 1,
                "payload": {"field_key": "project_type", "new_value": "Commercial"},
                "client_mutation_id": "mutation-2",
                "idempotency_key": "mutation-2",
            }
        )
        second_response = await repository.commit_mutation(
            second_body,
            user=user,
            impact=ImpactGraph().resolve("upsert", "project_profile"),
            operation_id="operation-2",
            diagnostics_id="diagnostics-2",
        )
        assert second_response.authoritative["project_type"] == "Commercial"

        replay = await repository.commit_mutation(
            body,
            user=user,
            impact=ImpactGraph().resolve("upsert", "project_profile"),
            operation_id="operation-replay",
            diagnostics_id="diagnostics-replay",
        )
        assert replay.audit_id == response.audit_id
        assert replay.authoritative == response.authoritative

        checker = PostgresSessionChecker(postgres_dsn)
        try:
            await checker.require_active(user=user, session_id="session-1")
            await checker.end_session(user=user, session_id="session-1")
            with pytest.raises(SessionCheckError, match="revoked"):
                await checker.require_active(user=user, session_id="session-1")
        finally:
            await checker._pool.close()
    finally:
        await repository._pool.close()


@pytest.mark.parametrize("field_key", ["unincurred", "incurred_manual"])
def test_postgres_blank_pending_cost_persists_active_zero_lock(postgres_dsn: str, field_key: str) -> None:
    _run_async(_assert_postgres_blank_pending_cost_zero_lock(postgres_dsn, field_key))


async def _assert_postgres_blank_pending_cost_zero_lock(postgres_dsn: str, field_key: str) -> None:
    from psycopg import AsyncConnection
    from psycopg.rows import dict_row

    cost_code = "01-00-0000"
    entity_id = f"project-1:{cost_code}:{field_key}"
    user = UserContext(
        user_id="pending-zero-admin",
        role="admin",
        project_ids=["project-1"],
    )
    repository = PostgresBusinessRepository(postgres_dsn)
    impact = ImpactGraph().resolve("upsert", "cost_code_override")
    try:
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """insert into cloud_cost_code_dict(
                      org_id,code,description,level,sort_index,revision,is_deleted
                    ) values('local',%s,'General Requirements',1,0,1,0)""",
                    (cost_code,),
                )

        initial = MutationDryRunRequest(
            operation="upsert",
            entity_type="cost_code_override",
            entity_id=entity_id,
            base_revision=0,
            payload={
                "project_id": "project-1",
                "cost_code": cost_code,
                "field_key": field_key,
                "cost_code_level": 1,
                "new_value": "600",
            },
            client_mutation_id="pending-zero-initial",
            idempotency_key="pending-zero-initial",
        )
        initial_response = await repository.commit_mutation(
            initial,
            user=user,
            impact=impact,
            operation_id="pending-zero-initial-op",
            diagnostics_id="pending-zero-initial-diag",
        )
        cleared = initial.model_copy(
            update={
                "base_revision": 1,
                "payload": {**initial.payload, "new_value": ""},
                "client_mutation_id": "pending-zero-cleared",
                "idempotency_key": "pending-zero-cleared",
            }
        )
        cleared_response = await repository.commit_mutation(
            cleared,
            user=user,
            impact=impact,
            operation_id="pending-zero-cleared-op",
            diagnostics_id="pending-zero-cleared-diag",
        )

        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """select override_value,revision,is_deleted,deleted_at
                    from cloud_cost_code_overrides
                    where org_id='local' and project_id='project-1'
                      and cost_code=%s and field_key=%s""",
                    (cost_code, field_key),
                )
                stored = await cur.fetchone()
        if field_key == "incurred_manual":
            restored = cleared.model_copy(update={
                "base_revision": 2,
                "payload": {**cleared.payload, "restore_auto": True},
                "client_mutation_id": "incurred-restore", "idempotency_key": "incurred-restore",
            })
            response = await repository.commit_mutation(
                restored, user=user, impact=impact,
                operation_id="incurred-restore-op", diagnostics_id="incurred-restore-diag",
            )
            assert response.revision == 3
            assert response.authoritative["is_deleted"] == 1
    finally:
        await repository._pool.close()

    assert initial_response.revision == 1
    assert cleared_response.revision == 2
    assert cleared_response.authoritative["override_value"] == "0"
    assert stored == {
        "override_value": "0",
        "revision": 2,
        "is_deleted": 0,
        "deleted_at": None,
    }


def test_postgres_source_idempotency_serializes_and_rejects_cross_path_reuse(
    postgres_dsn: str,
) -> None:
    _run_async(_assert_postgres_source_idempotency_is_global(postgres_dsn))


async def _assert_postgres_source_idempotency_is_global(postgres_dsn: str) -> None:
    from psycopg import AsyncConnection
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb

    repository = PostgresBusinessRepository(postgres_dsn)
    user = UserContext(user_id="source-idempotency-user", org_id="local")
    impact = ImpactGraph().resolve("import", "source_rows")
    idempotency_key = "shared-source-idempotency-key"
    body = SourceImportRequest(
        source_kind="source_rows",
        source_key="speed_lark",
        base_revision=0,
        client_import_id=idempotency_key,
        idempotency_key=idempotency_key,
        rows=[
            {
                "record_key": "speed_lark:request:idempotency-roundtrip",
                "request_no": "idempotency-roundtrip",
                "amount": "25.00",
            }
        ],
    )

    async def import_once(suffix: str):
        return await repository.import_source(
            body,
            user=user,
            impact=impact,
            operation_id=f"source-idempotency-{suffix}-op",
            diagnostics_id=f"source-idempotency-{suffix}-diag",
        )

    try:
        first, replay = await asyncio.gather(import_once("first"), import_once("replay"))
        assert replay == first
        assert first.revision == 1
        assert first.rows_imported == 1

        first_receipt = first.model_dump(mode="json")
        revision_before_late_replay = await repository.source_revision(
            source_kind="source_rows",
            source_key="speed_lark",
        )
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """update business_compute_jobs
                    set status='cancelled', project_ids='["late-project"]'::jsonb
                    where source_batch_id=%s""",
                    (first.source_batch_id,),
                )
                await cur.execute(
                    """update business_source_metadata
                    set updated_at=updated_at+1000,
                        status='success',
                        detail='later import metadata',
                        excel_path='later.xlsx'
                    where source_key='speed_lark'"""
                )

        late_replay = await import_once("late-replay")
        assert late_replay.model_dump(mode="json") == first_receipt
        assert (
            await repository.source_revision(
                source_kind="source_rows",
                source_key="speed_lark",
            )
            == revision_before_late_replay
        )

        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """select payload->'source_import_response' as response_snapshot
                    from business_mutations where idempotency_key=%s""",
                    (idempotency_key,),
                )
                stored_snapshot = (await cur.fetchone())["response_snapshot"]
                assert stored_snapshot == {
                    "version": 1,
                    "response": first_receipt,
                }
                await cur.execute(
                    """update business_mutations
                    set payload=payload-'source_import_response'
                    where idempotency_key=%s""",
                    (idempotency_key,),
                )

        legacy_replay = await import_once("legacy-replay")
        assert legacy_replay.revision == first.revision
        assert legacy_replay.source_batch_id == first.source_batch_id
        assert legacy_replay.source_meta.excel_path == "later.xlsx"
        assert all(job.status == "cancelled" for job in legacy_replay.queued_jobs)

        for malformed_version in (True, 1.0, 999):
            async with await AsyncConnection.connect(postgres_dsn) as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """update business_mutations
                        set payload=jsonb_set(
                            payload,
                            '{source_import_response}',
                            %s
                        )
                        where idempotency_key=%s""",
                        (
                            Jsonb(
                                {
                                    "version": malformed_version,
                                    "response": first_receipt,
                                }
                            ),
                            idempotency_key,
                        ),
                    )
            with pytest.raises(
                ValueError,
                match="source import response snapshot version is unsupported",
            ):
                await import_once(f"malformed-{malformed_version!r}-snapshot-replay")

        changed = body.model_copy(
            update={
                "rows": [{**body.rows[0], "amount": "26.00"}],
            }
        )
        with pytest.raises(MutationRejected) as changed_request:
            await repository.import_source(
                changed,
                user=user,
                impact=impact,
                operation_id="source-idempotency-changed-op",
                diagnostics_id="source-idempotency-changed-diag",
            )
        assert changed_request.value.status_code == 409
        assert changed_request.value.code == "idempotency_key_reused"

        cross_path = MutationDryRunRequest(
            operation="upsert",
            entity_type="project_profile",
            entity_id="project-1",
            base_revision=0,
            payload={"field_key": "project_type", "new_value": "Commercial"},
            client_mutation_id="cross-path-client-mutation",
            idempotency_key=idempotency_key,
        )
        with pytest.raises(MutationRejected) as reused_across_paths:
            await repository.commit_mutation(
                cross_path,
                user=user,
                impact=ImpactGraph().resolve("upsert", "project_profile"),
                operation_id="cross-path-op",
                diagnostics_id="cross-path-diag",
            )
        assert reused_across_paths.value.status_code == 409
        assert reused_across_paths.value.code == "idempotency_key_reused"

        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """select count(*) as count
                    from business_mutations where idempotency_key=%s""",
                    (idempotency_key,),
                )
                mutation_count = int((await cur.fetchone())["count"])
                await cur.execute(
                    """select count(*) as count
                    from source_import_batches where source_batch_id=%s""",
                    (first.source_batch_id,),
                )
                batch_count = int((await cur.fetchone())["count"])
    finally:
        await repository._pool.close()

    assert mutation_count == 1
    assert batch_count == 1


def test_project_profile_cross_project_write_rolls_back(postgres_dsn: str) -> None:
    _run_async(_assert_cross_project_write_rolls_back(postgres_dsn))


async def _assert_cross_project_write_rolls_back(postgres_dsn: str) -> None:
    body = MutationDryRunRequest(
        operation="upsert",
        entity_type="project_profile",
        entity_id="project-1",
        base_revision=0,
        payload={"field_key": "project_type", "new_value": "Forbidden"},
        client_mutation_id="mutation-denied",
        actor_session_id="session-1",
        idempotency_key="mutation-denied",
    )
    with pytest.raises(HTTPException) as denied:
        _require_project_access(
            [str(body.entity_id)],
            UserContext(user_id="user-2", role="editor", project_ids=["project-2"]),
        )
    assert denied.value.status_code == 403
    assert denied.value.detail["code"] == "project_access_denied"

    from psycopg import AsyncConnection

    async with await AsyncConnection.connect(postgres_dsn) as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "select count(*) from business_mutations where idempotency_key=%s",
                (body.idempotency_key,),
            )
            assert (await cur.fetchone())[0] == 0


def test_postgres_login_lockout_is_durable_under_concurrent_failures(postgres_dsn: str) -> None:
    _run_async(_assert_postgres_login_lockout(postgres_dsn))


async def _assert_postgres_login_lockout(postgres_dsn: str) -> None:
    store = PostgresAccountSecurityStore(
        dsn=postgres_dsn,
        failure_limit=2,
        lockout_seconds=60,
        escalation_seconds=60,
        escalation_after_locks=2,
        window_seconds=60,
    )
    try:
        decisions = await asyncio.gather(
            *(store.record_failure(username="alice", ip_address="127.0.0.1") for _ in range(2))
        )
        assert any(decision.locked for decision in decisions)
        assert sorted(decision.failure_count for decision in decisions) == [1, 2]
        assert sorted(decision.remaining_attempts for decision in decisions) == [0, 1]
        assert (await store.check_lock(username="alice", ip_address="127.0.0.1")).locked
    finally:
        await store._pool.close()


def test_postgres_password_change_clears_force_revokes_other_sessions_and_audits(
    postgres_dsn: str,
) -> None:
    _run_async(_assert_postgres_password_change_security(postgres_dsn))


async def _assert_postgres_password_change_security(postgres_dsn: str) -> None:
    from psycopg import AsyncConnection
    from psycopg.rows import dict_row

    async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "insert into business_user_security(user_id, force_password_change) values ('user-1', true)"
            )
    store = PostgresAccountSecurityStore(
        dsn=postgres_dsn,
        failure_limit=2,
        lockout_seconds=60,
        escalation_seconds=60,
        escalation_after_locks=2,
        window_seconds=60,
    )
    try:
        restore_force = await store.begin_password_change(
            user_id="user-1",
            current_session_id="session-1",
            token_force_password_change=True,
            operation_id="password-operation",
            diagnostics_id="password-diagnostics",
        )
        assert restore_force is True
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "select force_password_change from business_user_security where user_id = 'user-1'"
                )
                begun_security = await cur.fetchone()
                await cur.execute(
                    "select revoked_at from cloud_sessions where session_id = 'session-other'"
                )
                begun_other_session = await cur.fetchone()
                await cur.execute(
                    "select event_type from business_auth_audit "
                    "where user_id = 'user-1' order by audit_id"
                )
                begun_audit = [row["event_type"] for row in await cur.fetchall()]
        assert begun_security == {"force_password_change": True}
        assert begun_other_session is not None and begun_other_session["revoked_at"] is not None
        assert begun_audit == ["password_change_started"]

        await store.complete_password_change(
            user_id="user-1",
            current_session_id="session-1",
            operation_id="password-operation",
            diagnostics_id="password-diagnostics",
        )
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "select force_password_change from business_user_security where user_id = 'user-1'"
                )
                security = await cur.fetchone()
                await cur.execute(
                    "select event_type from business_auth_audit "
                    "where user_id = 'user-1' order by audit_id"
                )
                audit = [row["event_type"] for row in await cur.fetchall()]
        assert security == {"force_password_change": False}
        assert audit == ["password_change_started", "password_changed"]

        restore_force = await store.begin_password_change(
            user_id="user-2",
            current_session_id="session-2",
            token_force_password_change=False,
            operation_id="password-operation-rejected",
            diagnostics_id="password-diagnostics-rejected",
        )
        assert restore_force is False
        await store.abort_password_change(
            user_id="user-2",
            restore_force_password_change=restore_force,
            operation_id="password-operation-rejected",
            diagnostics_id="password-diagnostics-rejected",
        )
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "select force_password_change from business_user_security where user_id = 'user-2'"
                )
                aborted_security = await cur.fetchone()
                await cur.execute(
                    "select event_type from business_auth_audit "
                    "where user_id = 'user-2' order by audit_id"
                )
                aborted_audit = [row["event_type"] for row in await cur.fetchall()]
        assert aborted_security == {"force_password_change": False}
        assert aborted_audit == ["password_change_started", "password_change_rejected"]
    finally:
        await store._pool.close()


def test_postgres_master_mutations_are_typed_idempotent_and_fail_closed(postgres_dsn: str) -> None:
    _run_async(_assert_postgres_master_mutations(postgres_dsn))


def test_postgres_budget_override_and_custom_payloads_are_typed(postgres_dsn: str) -> None:
    _run_async(_assert_postgres_budget_custom(postgres_dsn))


async def _assert_postgres_budget_custom(postgres_dsn: str) -> None:
    repository = PostgresBusinessRepository(postgres_dsn)
    try:
        admin = UserContext(user_id="admin-1", role="admin")
        for index, (entity_type, entity_id, payload) in enumerate(
            (
                (
                    "project_cost_override",
                    "project-1:override_pending_cost_note",
                    {
                        "project_id": "project-1",
                        "field_key": "override_pending_cost_note",
                        "new_value": "review note",
                    },
                ),
                (
                    "custom_column",
                    "project_info:custom_note",
                    {"view_key": "project_info", "column_key": "custom_note", "label": "Note"},
                ),
                (
                    "custom_cell_value",
                    "project_info:project-1:custom_note",
                    {
                        "view_key": "project_info",
                        "row_key": "project-1",
                        "column_key": "custom_note",
                        "project_id": "project-1",
                        "new_value": "hello",
                    },
                ),
                (
                    "project_budget_version",
                    "project-1",
                    {"project_id": "project-1", "version": {"version_id": "v1", "is_current": True}},
                ),
            )
        ):
            body = MutationDryRunRequest(
                operation="upsert",
                entity_type=entity_type,
                entity_id=entity_id,
                base_revision=0,
                payload=payload,
                client_mutation_id=f"g3b-{index}",
                idempotency_key=f"g3b-{index}",
            )
            assert (
                await repository.commit_mutation(
                    body,
                    user=admin,
                    impact=ImpactGraph().resolve("upsert", entity_type),
                    operation_id=f"op-{index}",
                    diagnostics_id=f"diag-{index}",
                )
            ).authoritative

        version_two = MutationDryRunRequest(
            operation="upsert",
            entity_type="project_budget_version",
            entity_id="project-1",
            base_revision=1,
            payload={
                "project_id": "project-1",
                "version": {
                    "version_id": "v2",
                    "imported_at": "2026-07-11T09:00:00Z",
                    "imported_by": "admin-1",
                    "budget_amount": 0,
                    "source_file_name": "budget.xlsx",
                    "source_sheet_name": "Sheet1",
                    "header_row_number": 0,
                    "summary_row_index": -1,
                    "summary_row_manual": False,
                    "original_columns": ["Cost Code", "Amount"],
                    "snapshot": [{"cost_code": "01", "amount": 0}],
                    "column_label_map": {"amount": "Amount"},
                    "recognized": {"01": True},
                    "tab_alias": "Primary",
                },
            },
            client_mutation_id="g3b-budget-v2",
            idempotency_key="g3b-budget-v2",
        )
        version_two_response = await repository.commit_mutation(
            version_two,
            user=admin,
            impact=ImpactGraph().resolve("upsert", "project_budget_version"),
            operation_id="op-budget-v2",
            diagnostics_id="diag-budget-v2",
        )
        assert version_two_response.authoritative["version_id"] == "v2"
        assert version_two_response.authoritative["is_current"] == 1
        assert version_two_response.authoritative["budget_amount"] == 0
        assert version_two_response.authoritative["summary_row_manual"] == 0
        assert version_two_response.authoritative["budget_tab"]["tab_alias"] == "Primary"

        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """select version_id, is_current from cloud_project_budget_versions
                where org_id='local' and project_id='project-1' order by version_id"""
                )
                assert await cur.fetchall() == [
                    {"version_id": "v1", "is_current": 0},
                    {"version_id": "v2", "is_current": 1},
                ]

        set_current = MutationDryRunRequest(
            operation="set_current",
            entity_type="project_budget_version",
            entity_id="project-1",
            base_revision=2,
            payload={"project_id": "project-1", "version_id": "v1"},
            client_mutation_id="g3b-budget-current-v1",
            idempotency_key="g3b-budget-current-v1",
        )
        current_response = await repository.commit_mutation(
            set_current,
            user=admin,
            impact=ImpactGraph().resolve("set_current", "project_budget_version"),
            operation_id="op-budget-current-v1",
            diagnostics_id="diag-budget-current-v1",
        )
        assert current_response.authoritative["version_id"] == "v1"
        assert current_response.authoritative["is_current"] == 1

        soft_delete = MutationDryRunRequest(
            operation="soft_delete",
            entity_type="project_budget_version",
            entity_id="project-1",
            base_revision=3,
            payload={"project_id": "project-1"},
            client_mutation_id="g3b-budget-delete",
            idempotency_key="g3b-budget-delete",
        )
        deleted_response = await repository.commit_mutation(
            soft_delete,
            user=admin,
            impact=ImpactGraph().resolve("soft_delete", "project_budget_version"),
            operation_id="op-budget-delete",
            diagnostics_id="diag-budget-delete",
        )
        assert deleted_response.authoritative["budget_tab"]["is_deleted"] == 1
        assert deleted_response.authoritative["budget_tab"]["deleted_at"] is not None

        restore = MutationDryRunRequest(
            operation="restore",
            entity_type="project_budget_version",
            entity_id="project-1",
            base_revision=4,
            payload={"project_id": "project-1"},
            client_mutation_id="g3b-budget-restore",
            idempotency_key="g3b-budget-restore",
        )
        restored_response = await repository.commit_mutation(
            restore,
            user=admin,
            impact=ImpactGraph().resolve("restore", "project_budget_version"),
            operation_id="op-budget-restore",
            diagnostics_id="diag-budget-restore",
        )
        assert restored_response.authoritative["budget_tab"]["is_deleted"] == 0
        assert restored_response.authoritative["budget_tab"]["deleted_at"] is None
        assert (
            await repository.commit_mutation(
                restore,
                user=admin,
                impact=ImpactGraph().resolve("restore", "project_budget_version"),
                operation_id="op-budget-restore-replay",
                diagnostics_id="diag-budget-restore-replay",
            )
        ) == restored_response
    finally:
        await repository._pool.close()


async def _assert_postgres_master_mutations(postgres_dsn: str) -> None:
    repository = PostgresBusinessRepository(postgres_dsn)
    try:
        admin = UserContext(user_id="admin-1", role="admin")
        project = MutationDryRunRequest(
            operation="upsert",
            entity_type="project_master",
            entity_id="project-1",
            base_revision=0,
            payload={"field_key": "project_info_project_name", "new_value": "Alpha"},
            client_mutation_id="project-master-1",
            idempotency_key="project-master-1",
        )
        first = await repository.commit_mutation(
            project,
            user=admin,
            impact=ImpactGraph().resolve("upsert", "project_master"),
            operation_id="op-p",
            diagnostics_id="diag-p",
        )
        assert first.authoritative["project_name"] == "Alpha"
        assert (
            await repository.commit_mutation(
                project,
                user=admin,
                impact=ImpactGraph().resolve("upsert", "project_master"),
                operation_id="op-replay",
                diagnostics_id="diag-replay",
            )
        ).authoritative == first.authoritative
        vendor = MutationDryRunRequest(
            operation="upsert",
            entity_type="vendor_master",
            entity_id="vendor-1",
            base_revision=0,
            payload={"field_key": "supplier_name", "new_value": "Acme Prime"},
            client_mutation_id="vendor-master-1",
            idempotency_key="vendor-master-1",
        )
        vendor_response = await repository.commit_mutation(
            vendor,
            user=admin,
            impact=ImpactGraph().resolve("upsert", "vendor_master"),
            operation_id="op-v",
            diagnostics_id="diag-v",
        )
        assert vendor_response.authoritative["vendor_name"] == "Acme Prime"
        assert all(job.request_scope == {"candidate_change": True, "mutation_entity_type": "vendor_master",
                                         "dependency_global": True, "financial_change": True,
                                         "requires_supplier_rollup": True} for job in vendor_response.queued_jobs)
        stale = vendor.model_copy(
            update={
                "idempotency_key": "vendor-master-stale",
                "client_mutation_id": "vendor-master-stale",
            }
        )
        with pytest.raises(RevisionConflict):
            await repository.commit_mutation(
                stale,
                user=admin,
                impact=ImpactGraph().resolve("upsert", "vendor_master"),
                operation_id="op-stale",
                diagnostics_id="diag-stale",
            )
        off_process = vendor.model_copy(
            update={
                "entity_type": "off_process_cost",
                "entity_id": "off-process-1",
                "base_revision": 0,
                "payload": {
                    "row_id": "off-process-1",
                    "project_id": "project-1",
                    "project_name": "Alpha",
                    "cost_code": "01",
                    "amount": "125.50",
                    "cost_item": "Permit",
                    "include_in_dynamic": "Yes",
                },
                "idempotency_key": "off-process-1",
                "client_mutation_id": "off-process-1",
            }
        )
        off_process_response = await repository.commit_mutation(
            off_process,
            user=admin,
            impact=ImpactGraph().resolve("upsert", "off_process_cost"),
            operation_id="op-off-process",
            diagnostics_id="diag-off-process",
        )
        assert off_process_response.revision == 1
        assert off_process_response.authoritative["id"] == "off-process-1"
        assert off_process_response.authoritative["amount"] == "125.50"
        assert off_process_response.event_sequence is not None
        assert off_process_response.content_hash
        assert (
            await repository.commit_mutation(
                off_process,
                user=admin,
                impact=ImpactGraph().resolve("upsert", "off_process_cost"),
                operation_id="op-off-process-replay",
                diagnostics_id="diag-off-process-replay",
            )
            == off_process_response
        )

        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """select entity_type,revision,authoritative_result
                from business_mutations where audit_id=%s""",
                    (off_process_response.audit_id,),
                )
                audit = await cur.fetchone()
        assert audit == {
            "entity_type": "off_process_cost",
            "revision": 1,
            "authoritative_result": off_process_response.authoritative,
        }
    finally:
        await repository._pool.close()
