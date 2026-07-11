"""Real PostgreSQL acceptance for the first typed business mutation slice."""

from __future__ import annotations

import asyncio
import os
import re
import uuid
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

from business_api.account_security import PostgresAccountSecurityStore
from business_api.app import _scope_project_payload
from business_api.impact import ImpactGraph
from business_api.models import MutationDryRunRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected
from business_api.sessions import PostgresSessionChecker, SessionCheckError

_SHADOW_SCHEMA_RE = re.compile(r"^costflow_lane_a_[0-9a-f]+$")


def _shadow_test_target(dsn: str, schema: str = "") -> tuple[str, bool]:
    parsed = urlsplit(dsn)
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise ValueError("COSTFLOW_TEST_POSTGRES_DSN must be a PostgreSQL URL")
    if unquote(parsed.path) != "/costflow_shadow":
        raise ValueError("COSTFLOW_TEST_POSTGRES_DSN must target costflow_shadow")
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
    assert [row["row_key"] for row in scoped["rows"]] == ["project-1"]
    assert scoped["entity_revisions"] == {"project-1": 2}


def test_shadow_postgres_target_rejects_non_shadow_database_and_bad_schema() -> None:
    with pytest.raises(ValueError, match="costflow_shadow"):
        _shadow_test_target("postgresql://user:pass@localhost/costflow_production")
    with pytest.raises(ValueError, match="approved lane A schema"):
        _shadow_test_target("postgresql://user:pass@localhost/costflow_shadow", "public")
    assert _shadow_test_target(
        "postgresql://user:pass@localhost/costflow_shadow",
        "costflow_lane_a_abcdef",
    ) == ("costflow_lane_a_abcdef", True)


@pytest.fixture
def postgres_dsn():
    base_dsn = os.environ.get("COSTFLOW_TEST_POSTGRES_DSN")
    if not base_dsn:
        pytest.skip("COSTFLOW_TEST_POSTGRES_DSN is required for real PostgreSQL acceptance")
    schema, precreated_schema = _shadow_test_target(
        base_dsn,
        os.environ.get("COSTFLOW_TEST_POSTGRES_SCHEMA", "").strip(),
    )
    from psycopg import Connection, conninfo

    admin = Connection.connect(base_dsn, autocommit=True)
    try:
        current_database = admin.execute("select current_database()").fetchone()[0]
        if current_database != "costflow_shadow":
            raise RuntimeError("connected PostgreSQL database is not costflow_shadow")
        admin.execute("set lock_timeout = '2s'")
        admin.execute("set statement_timeout = '15s'")
        admin.execute("set application_name = 'costflow-lane-a-tests'")
        if not precreated_schema:
            admin.execute(f'create schema "{schema}"')
        dsn = conninfo.make_conninfo(base_dsn, options=f"-c search_path={schema}")
        with Connection.connect(dsn) as conn:
            conn.execute("set lock_timeout = '2s'")
            conn.execute("set statement_timeout = '15s'")
            conn.execute("set application_name = 'costflow-lane-a-tests'")
            conn.execute(Path("business_api/sql/001_phase1_schema.sql").read_text(encoding="utf-8"))
            conn.execute(
                Path("business_api/sql/010_business_mutation_write_contract.sql").read_text(
                    encoding="utf-8"
                )
            )
            conn.execute(
                """
                create table cloud_project_master(
                    org_id text not null, project_id text not null, is_deleted integer not null default 0,
                    primary key(org_id, project_id)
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
                    primary key(org_id, project_id)
                );
                create table cloud_sessions(
                    session_id text primary key, user_id text not null, revoked_at timestamptz
                );
                insert into cloud_project_master(org_id, project_id) values ('local', 'project-1');
                insert into cloud_sessions(session_id, user_id) values ('session-1', 'user-1');
                """
            )
            conn.execute(
                Path("business_api/sql/013_project_profile_typed_write.sql").read_text(
                    encoding="utf-8"
                )
            )
            conn.execute(
                Path("business_api/sql/015_auth_security_state.sql").read_text(encoding="utf-8")
            )
        yield dsn
    finally:
        if not precreated_schema:
            admin.execute(f'drop schema if exists "{schema}" cascade')
        admin.close()


def test_project_profile_roundtrip_and_logout_are_cloud_authoritative(postgres_dsn: str) -> None:
    asyncio.run(_assert_project_profile_roundtrip_and_logout(postgres_dsn))


async def _assert_project_profile_roundtrip_and_logout(postgres_dsn: str) -> None:
    repository = PostgresBusinessRepository(postgres_dsn)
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
    await checker.require_active(user=user, session_id="session-1")
    await checker.end_session(user=user, session_id="session-1")
    with pytest.raises(SessionCheckError, match="revoked"):
        await checker.require_active(user=user, session_id="session-1")


def test_project_profile_cross_project_write_rolls_back(postgres_dsn: str) -> None:
    asyncio.run(_assert_cross_project_write_rolls_back(postgres_dsn))


async def _assert_cross_project_write_rolls_back(postgres_dsn: str) -> None:
    repository = PostgresBusinessRepository(postgres_dsn)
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
    with pytest.raises(MutationRejected, match="cannot edit"):
        await repository.commit_mutation(
            body,
            user=UserContext(user_id="user-2", role="editor", project_ids=["project-2"]),
            impact=ImpactGraph().resolve("upsert", "project_profile"),
            operation_id="operation-denied",
            diagnostics_id="diagnostics-denied",
        )


def test_postgres_login_lockout_is_durable_under_concurrent_failures(postgres_dsn: str) -> None:
    asyncio.run(_assert_postgres_login_lockout(postgres_dsn))


async def _assert_postgres_login_lockout(postgres_dsn: str) -> None:
    store = PostgresAccountSecurityStore(
        dsn=postgres_dsn,
        failure_limit=2,
        lockout_seconds=60,
        escalation_seconds=60,
        escalation_after_locks=2,
        window_seconds=60,
    )
    decisions = await asyncio.gather(
        *(store.record_failure(username="alice", ip_address="127.0.0.1") for _ in range(2))
    )
    assert any(decision.locked for decision in decisions)
    assert (await store.check_lock(username="alice", ip_address="127.0.0.1")).locked


def test_postgres_password_change_clears_force_revokes_other_sessions_and_audits(
    postgres_dsn: str,
) -> None:
    asyncio.run(_assert_postgres_password_change_security(postgres_dsn))


async def _assert_postgres_password_change_security(postgres_dsn: str) -> None:
    from psycopg import AsyncConnection
    from psycopg.rows import dict_row

    async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "insert into cloud_sessions(session_id, user_id) values ('session-other', 'user-1')"
            )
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
                "select revoked_at from cloud_sessions where session_id = 'session-other'"
            )
            other_session = await cur.fetchone()
            await cur.execute("select event_type from business_auth_audit where user_id = 'user-1'")
            audit = await cur.fetchone()
    assert security == {"force_password_change": False}
    assert other_session is not None and other_session["revoked_at"] is not None
    assert audit == {"event_type": "password_changed"}
