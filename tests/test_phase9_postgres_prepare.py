from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_postgres_prepare  # noqa: E402
from phase9_postgres_prepare import (  # noqa: E402
    _apply_business_role_rls_policies,
    _build_dsn,
    _business_role_rls_policy_preview_sql,
    _grant_preview_sql,
    _local_env_updates,
    _mask_dsn,
    _psql_cmd,
    _resolve_db_targets,
)


def test_resolve_db_targets_shared_prod_reuses_remote_postgres_db() -> None:
    targets = _resolve_db_targets(
        topology="shared-prod-db",
        remote_env={"POSTGRES_DB": "postgres"},
        prod_db_name="",
        staging_db_name="",
        shadow_db_name="",
    )

    assert targets == {
        "prod": "postgres",
        "staging": "costflow_staging",
        "shadow": "costflow_shadow",
    }


def test_resolve_db_targets_isolated_prod_uses_dedicated_default() -> None:
    targets = _resolve_db_targets(
        topology="isolated-prod-db",
        remote_env={"POSTGRES_DB": "postgres"},
        prod_db_name="",
        staging_db_name="stage_x",
        shadow_db_name="shadow_x",
    )

    assert targets == {
        "prod": "costflow_prod",
        "staging": "stage_x",
        "shadow": "shadow_x",
    }


def test_resolve_db_targets_shared_prod_rejects_conflicting_prod_name() -> None:
    with pytest.raises(RuntimeError, match="shared-prod-db must reuse remote POSTGRES_DB"):
        _resolve_db_targets(
            topology="shared-prod-db",
            remote_env={"POSTGRES_DB": "postgres"},
            prod_db_name="costflow_prod",
            staging_db_name="",
            shadow_db_name="",
        )


def test_build_dsn_url_encodes_password_and_db_name() -> None:
    dsn = _build_dsn(
        role_name="costflow_business",
        password="A b+c/123",
        host="db",
        port="5432",
        db_name="prod/main",
    )

    assert dsn == "postgresql://costflow_business:A%20b%2Bc%2F123@db:5432/prod%2Fmain"


def test_mask_dsn_hides_password() -> None:
    assert (
        _mask_dsn("postgresql://costflow_business:secret@db:5432/postgres")
        == "postgresql://costflow_business:***@db:5432/postgres"
    )


def test_grant_preview_includes_read_only_cloud_tables() -> None:
    preview = "\n".join(_grant_preview_sql(role_name="costflow_business", db_name="postgres"))

    assert 'grant select on table "ai_cost_analysis"' in preview
    assert '"cloud_project_master"' in preview
    assert '"cloud_vendor_master"' in preview
    assert 'grant select, insert, update, delete on table "business_revisions"' in preview
    assert 'create policy costflow_business_select on public."cloud_project_master"' in preview
    assert 'for select to "costflow_business" using (true)' in preview


def test_business_role_rls_policy_preview_separates_read_and_write_tables() -> None:
    preview = "\n".join(_business_role_rls_policy_preview_sql(role_name="costflow_business"))

    assert 'create policy costflow_business_all on public."business_revisions"' in preview
    assert 'for all to "costflow_business" using (true) with check (true)' in preview
    assert 'create policy costflow_business_select on public."cloud_project_master"' in preview
    assert 'for select to "costflow_business" using (true)' in preview


def test_apply_business_role_rls_policies_uses_existing_table_lists(monkeypatch) -> None:
    captured: dict[str, str] = {}

    def fake_run(values, remote_cmd, **kwargs):
        captured["cmd"] = remote_cmd
        return ""

    monkeypatch.setattr(phase9_postgres_prepare, "_run_remote_capture", fake_run)

    _apply_business_role_rls_policies(
        {"PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase"},
        compose_file="docker-compose.yml",
        role_name="costflow_business",
        db_name="postgres",
        writable_tables=["business_revisions"],
        readable_tables=["cloud_project_master"],
    )

    assert (
        'drop policy if exists costflow_business_all on public."business_revisions"'
        in captured["cmd"]
    )
    assert 'create policy costflow_business_all on public."business_revisions"' in captured["cmd"]
    assert (
        'create policy costflow_business_select on public."cloud_project_master"' in captured["cmd"]
    )


def test_local_env_updates_build_masked_and_secret_dsns() -> None:
    db_targets, write_updates, masked_updates = _local_env_updates(
        {},
        remote_env={
            "POSTGRES_HOST": "db",
            "POSTGRES_PORT": "5432",
            "POSTGRES_DB": "postgres",
        },
        topology="shared-prod-db",
        role_name="costflow_business",
        prod_db_name="",
        staging_db_name="",
        shadow_db_name="",
        password="S3cret!",
    )

    assert db_targets["prod"] == "postgres"
    assert (
        write_updates["PHASE9_PROD_DB_DSN"]
        == "postgresql://costflow_business:S3cret%21@db:5432/postgres"
    )
    assert (
        masked_updates["PHASE9_PROD_DB_DSN"]
        == "postgresql://costflow_business:***@db:5432/postgres"
    )
    assert write_updates["PHASE9_SHADOW_DB_DSN"].endswith("@db:5432/costflow_shadow")


def test_psql_cmd_pipes_sql_through_stdin_to_preserve_dollar_quotes() -> None:
    command = _psql_cmd("docker-compose.yml", "do $$ begin raise notice 'ok'; end $$;")

    assert "printf %s" in command
    assert "psql -U postgres -d postgres -Atq" in command
    assert "-Atqc" not in command
    assert "do $$ begin" in command


def test_apply_report_writes_local_env_only_after_remote_verification(
    monkeypatch, tmp_path
) -> None:
    calls: list[str] = []

    monkeypatch.setattr(
        phase9_postgres_prepare,
        "_apply_role",
        lambda *args, **kwargs: calls.append("role"),
    )
    monkeypatch.setattr(
        phase9_postgres_prepare,
        "_apply_database_creation",
        lambda *args, **kwargs: calls.append("create_db"),
    )
    monkeypatch.setattr(
        phase9_postgres_prepare,
        "_apply_database_grants",
        lambda *args, **kwargs: calls.append("grant") or ([], []),
    )
    monkeypatch.setattr(
        phase9_postgres_prepare,
        "_verify_role_login",
        lambda *args, **kwargs: calls.append("verify"),
    )
    monkeypatch.setattr(
        phase9_postgres_prepare,
        "_write_local_env",
        lambda *args, **kwargs: calls.append("write_env"),
    )

    report = {
        "topology": "shared-prod-db",
        "remote": {"existing_databases": []},
        "plan": {
            "role_name": "costflow_business",
            "target_databases": {"prod": "postgres"},
        },
        "_secret_write_updates": {
            "PHASE9_BUSINESS_DB_PASSWORD": "S3cret!",
            "PHASE9_PROD_DB_DSN": "postgresql://costflow_business:S3cret%21@db:5432/postgres",
        },
    }

    steps = phase9_postgres_prepare.apply_report(
        {"PHASE9_SERVER_COMPOSE_FILE": "docker-compose.yml"},
        report,
        env_path=tmp_path / "phase9.env",
    )

    assert calls == ["role", "create_db", "grant", "verify", "write_env"]
    assert steps[-1].name == "env:write"


def test_verify_role_login_uses_tcp_password_auth(monkeypatch) -> None:
    captured: dict[str, str] = {}

    def fake_run(values, remote_cmd, **kwargs):
        captured["cmd"] = remote_cmd
        return "postgres"

    monkeypatch.setattr(phase9_postgres_prepare, "_run_remote_capture", fake_run)

    phase9_postgres_prepare._verify_role_login(
        {"PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase"},
        compose_file="docker-compose.yml",
        role_name="costflow_business",
        password="S3cret!",
        db_name="postgres",
    )

    assert "psql -h 127.0.0.1 -U costflow_business -d postgres" in captured["cmd"]


def test_apply_database_creation_uses_plain_create_database(monkeypatch) -> None:
    captured: dict[str, str] = {}

    def fake_run(values, remote_cmd, **kwargs):
        captured["cmd"] = remote_cmd
        return ""

    monkeypatch.setattr(phase9_postgres_prepare, "_run_remote_capture", fake_run)

    phase9_postgres_prepare._apply_database_creation(
        {"PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase"},
        compose_file="docker-compose.yml",
        db_name="costflow_staging",
    )

    assert "create database" in captured["cmd"]
    assert "costflow_staging" in captured["cmd"]
    assert "do $$" not in captured["cmd"]
