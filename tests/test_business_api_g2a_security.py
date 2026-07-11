"""G2a production fail-closed and project-scope acceptance checks."""

from __future__ import annotations

from pathlib import Path

import pytest

from business_api.app import _scope_project_payload, create_app
from business_api.config import Settings
from business_api.models import UserContext
from business_api.repository import InMemoryBusinessRepository


def _editor() -> UserContext:
    return UserContext(user_id="editor-1", role="editor", project_ids=["project-1"])


def test_non_admin_read_scope_matrix_fails_closed_for_unattributed_rows() -> None:
    matrix = {
        "projects": [{"project_uid": "project-1"}, {"project_uid": "project-2"}],
        "vendors": [{"vendor_uid": "vendor-1"}],
        "project_info": {"rows": [{"row_key": "project-1"}, {"row_key": "project-2"}]},
        "cost_summary": {
            "rows": [
                {"row_key": "project-1", "values": {"summary_project_id": "project-1"}},
                {"row_key": "project-2", "values": {"summary_project_id": "project-2"}},
            ]
        },
        "off_process": {"rows": [{"project_id": "project-1"}, {"project_id": "project-2"}]},
        "source_transactions": {"rows": [{"record_key": "source-row-1"}]},
    }
    scoped = {name: _scope_project_payload(payload, _editor()) for name, payload in matrix.items()}

    assert [row["project_uid"] for row in scoped["projects"]] == ["project-1"]
    assert scoped["vendors"] == []
    assert [row["row_key"] for row in scoped["project_info"]["rows"]] == ["project-1"]
    assert [row["row_key"] for row in scoped["cost_summary"]["rows"]] == ["project-1"]
    assert scoped["off_process"]["rows"] == [{"project_id": "project-1"}]
    assert scoped["source_transactions"]["rows"] == []


def test_production_rejects_missing_postgres_and_local_fallbacks() -> None:
    with pytest.raises(RuntimeError, match="BUSINESS_DB_DSN"):
        create_app(Settings(runtime_environment="production"))
    with pytest.raises(RuntimeError, match="BUSINESS_READ_DB_PATH"):
        create_app(
            Settings(
                runtime_environment="production",
                business_db_dsn="postgresql://costflow_business@db/costflow",
                business_read_db_path="local.db",
            )
        )
    with pytest.raises(RuntimeError, match="active session"):
        create_app(
            Settings(
                runtime_environment="production",
                business_db_dsn="postgresql://costflow_business@db/costflow",
                active_session_enforcement_enabled=False,
            )
        )
    with pytest.raises(RuntimeError, match="PostgresBusinessRepository"):
        create_app(
            Settings(
                runtime_environment="production",
                business_db_dsn="postgresql://costflow_business@db/costflow",
            ),
            repository=InMemoryBusinessRepository(),
        )


def test_revoke_migration_catalog_covers_roles_domain_objects_and_defaults() -> None:
    migration = Path("business_api/sql/014_revoke_direct_domain_access.sql").read_text(
        encoding="utf-8"
    )
    for required in (
        "anon",
        "authenticated",
        "business_mutations",
        "cloud_project_profile",
        "source_transactions",
        "all sequences",
        "all functions",
        "alter default privileges",
    ):
        assert required in migration


def test_production_readiness_checks_restricted_role_migrations_and_direct_denies() -> None:
    from business_api.app import _require_postgres_ready

    source = Path(_require_postgres_ready.__code__.co_filename).read_text(encoding="utf-8")
    for required in (
        "current_user = 'costflow_business'",
        "authoritative_result",
        "business_revisions",
        "cloud_sessions",
        "has_table_privilege('anon'",
        "has_table_privilege('authenticated'",
    ):
        assert required in source
