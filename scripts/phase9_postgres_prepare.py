"""Inspect or prepare the remote Postgres topology for Phase 9 cutover.

This script separates database topology work from container deployment:

- default mode is read-only inspection
- optional topology planning derives prod/staging/shadow DSNs without printing secrets
- `--write-env` updates the local secret env file outside the repo
- `--apply` creates the login role, creates missing databases, and grants the
  current minimum database-level access needed before migrations
"""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from phase9_prepare_env import (
    DEFAULT_ENV_PATH,
    _parse_env,
    _parse_key_value_text,
    _render,
    _strong_password,
)

DEFAULT_ROLE_NAME = "costflow_business"
DEFAULT_STAGING_DB = "costflow_staging"
DEFAULT_SHADOW_DB = "costflow_shadow"
DEFAULT_ISOLATED_PROD_DB = "costflow_prod"
SUPPORTED_TOPOLOGIES = {
    "shared-prod-db": "reuse current remote POSTGRES_DB for production; create staging/shadow databases on the same Postgres instance",
    "isolated-prod-db": "create dedicated prod/staging/shadow databases on the same Postgres instance",
}
BUSINESS_TABLES = (
    "business_revisions",
    "business_mutations",
    "business_compute_jobs",
    "business_diagnostics",
    "business_report_snapshots",
    "data_source_meta",
    "source_import_batches",
    "source_transactions",
)
BUSINESS_READ_TABLES = (
    "ai_cost_analysis",
    "cell_state",
    "cloud_budget_import_batches",
    "cloud_budget_rows",
    "cloud_contract_ledger",
    "cloud_contract_ledger_lines",
    "cloud_contract_row_overrides",
    "cloud_cost_code_dict",
    "cloud_cost_code_overrides",
    "cloud_cost_snapshots",
    "cloud_custom_cell_values",
    "cloud_custom_columns",
    "cloud_filter_synonyms",
    "cloud_off_process_cost",
    "cloud_permission_rules",
    "cloud_project_budget_tabs",
    "cloud_project_budget_versions",
    "cloud_project_cost_overrides",
    "cloud_project_mapping",
    "cloud_project_master",
    "cloud_project_profile",
    "cloud_report_revision_versions",
    "cloud_report_snapshots",
    "cloud_report_versions",
    "cloud_rescue_requests",
    "cloud_user_column_preferences",
    "cloud_user_project_permissions",
    "cloud_vendor_mapping",
    "cloud_vendor_master",
    "cloud_worker_master",
    "split_rows",
)
BACKUP_SCRIPT_PATH = "/opt/costflow/backup.sh"
BACKUP_HOURLY_DIR = "/opt/costflow/backups/hourly"
BACKUP_DAILY_DIR = "/opt/costflow/backups/daily"


@dataclass
class StepResult:
    name: str
    status: str
    detail: str


def _step(name: str, status: str, detail: str) -> StepResult:
    return StepResult(name=name, status=status, detail=detail)


def _ssh_base(values: dict[str, str]) -> list[str]:
    host = (values.get("PHASE9_SSH_HOST") or "").strip()
    user = (values.get("PHASE9_SSH_USER") or "").strip()
    key_path = (values.get("PHASE9_SSH_KEY_PATH") or "").strip()
    port = (values.get("PHASE9_SSH_PORT") or "22").strip() or "22"
    if not host or not user or not key_path:
        raise RuntimeError("SSH host/user/key path is incomplete")
    key_file = Path(key_path).expanduser()
    if not key_file.is_file():
        raise RuntimeError(f"SSH key not found: {key_file}")
    return [
        "ssh",
        "-i",
        str(key_file),
        "-p",
        port,
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "ConnectTimeout=8",
        f"{user}@{host}",
    ]


def _run(cmd: list[str], *, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _ssh(values: dict[str, str], remote_cmd: str, *, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return _run([*_ssh_base(values), remote_cmd], timeout=timeout)


def _docker_cmd(cmd: str) -> str:
    return f"(docker {cmd} 2>/dev/null || sudo -n docker {cmd})"


def _remote_path(values: dict[str, str], relative: str) -> str:
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    if not server_dir:
        raise RuntimeError("PHASE9_SERVER_SUPABASE_DIR is missing")
    return f"{server_dir}/{relative}"


def _sql_ident(value: str) -> str:
    return '"' + str(value or "").replace('"', '""') + '"'


def _sql_literal(value: str) -> str:
    return "'" + str(value or "").replace("'", "''") + "'"


def _mask_dsn(dsn: str) -> str:
    value = str(dsn or "").strip()
    if not value:
        return ""
    if "://" not in value or "@" not in value:
        return value
    prefix, rest = value.split("://", 1)
    credentials, suffix = rest.split("@", 1)
    if ":" not in credentials:
        return f"{prefix}://***@{suffix}"
    user, _password = credentials.split(":", 1)
    return f"{prefix}://{user}:***@{suffix}"


def _build_dsn(*, role_name: str, password: str, host: str, port: str, db_name: str) -> str:
    return (
        f"postgresql://{quote(str(role_name or '').strip(), safe='')}:"
        f"{quote(str(password or '').strip(), safe='')}@"
        f"{str(host or '').strip()}:{str(port or '').strip()}/{quote(str(db_name or '').strip(), safe='')}"
    )


def _psql_cmd(compose_file: str, sql: str, *, database: str = "postgres") -> str:
    quoted_compose = shlex.quote(compose_file)
    quoted_db = shlex.quote(database)
    return (
        f"printf %s {shlex.quote(sql)} | "
        + _docker_cmd(
            f"compose -f {quoted_compose} exec -T db psql -U postgres -d {quoted_db} -Atq"
        )
    )


def _run_remote_capture(
    values: dict[str, str],
    remote_cmd: str,
    *,
    timeout: int = 60,
    allow_empty: bool = True,
) -> str:
    completed = _ssh(values, remote_cmd, timeout=timeout)
    if completed.returncode != 0:
        message = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(message or f"remote command failed: {remote_cmd}")
    output = (completed.stdout or "").strip()
    if not allow_empty and not output:
        raise RuntimeError(f"remote command returned empty output: {remote_cmd}")
    return output


def _remote_env(values: dict[str, str]) -> dict[str, str]:
    env_path = _remote_path(values, ".env")
    return _parse_key_value_text(_run_remote_capture(values, f"cat {shlex.quote(env_path)}"))


def _remote_database_names(values: dict[str, str], compose_file: str) -> list[str]:
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    sql = "select datname from pg_database where datistemplate = false order by datname;"
    output = _run_remote_capture(
        values,
        f"cd {shlex.quote(server_dir)} && {_psql_cmd(compose_file, sql)}",
    )
    return [line.strip() for line in output.splitlines() if line.strip()]


def _remote_role_exists(values: dict[str, str], compose_file: str, *, role_name: str) -> bool:
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    sql = f"select rolname from pg_roles where rolname = {_sql_literal(role_name)};"
    output = _run_remote_capture(
        values,
        f"cd {shlex.quote(server_dir)} && {_psql_cmd(compose_file, sql)}",
    )
    return bool(output.strip())


def _latest_backup_command(path: str) -> str:
    directory = shlex.quote(path)
    return (
        f"ls -1t {directory}/costflow-*.dump {directory}/costflow-*.dump.zst "
        "2>/dev/null | head -n 1"
    )


def _latest_backup_file(values: dict[str, str], path: str) -> str:
    command = _latest_backup_command(path)
    try:
        return _run_remote_capture(values, command)
    except RuntimeError:
        return ""


def _backup_status(values: dict[str, str]) -> dict[str, Any]:
    script_present = False
    cron_present = False
    try:
        _run_remote_capture(values, f"test -x {shlex.quote(BACKUP_SCRIPT_PATH)} && echo present", allow_empty=False)
        script_present = True
    except RuntimeError:
        script_present = False
    try:
        cron_marker = _run_remote_capture(
            values,
            " || ".join(
                [
                    "test -f /etc/cron.d/costflow-backup && echo /etc/cron.d/costflow-backup",
                    "grep -R \"costflow-backup\" /etc/cron.d /etc/crontab 2>/dev/null | head -n 1",
                ]
            ),
        )
        cron_present = bool(cron_marker.strip())
    except RuntimeError:
        cron_present = False
    return {
        "script_path": BACKUP_SCRIPT_PATH,
        "script_present": script_present,
        "cron_present": cron_present,
        "latest_hourly_dump": _latest_backup_file(values, BACKUP_HOURLY_DIR),
        "latest_daily_dump": _latest_backup_file(values, BACKUP_DAILY_DIR),
    }


def _resolve_db_targets(
    *,
    topology: str,
    remote_env: dict[str, str],
    prod_db_name: str,
    staging_db_name: str,
    shadow_db_name: str,
) -> dict[str, str]:
    base_remote_prod = (remote_env.get("POSTGRES_DB") or "postgres").strip() or "postgres"
    clean_prod = str(prod_db_name or "").strip()
    clean_staging = str(staging_db_name or "").strip() or DEFAULT_STAGING_DB
    clean_shadow = str(shadow_db_name or "").strip() or DEFAULT_SHADOW_DB
    if topology == "shared-prod-db":
        if clean_prod and clean_prod != base_remote_prod:
            raise RuntimeError(
                f"shared-prod-db must reuse remote POSTGRES_DB={base_remote_prod}; got prod db {clean_prod}"
            )
        clean_prod = base_remote_prod
    elif topology == "isolated-prod-db":
        clean_prod = clean_prod or DEFAULT_ISOLATED_PROD_DB
    else:
        raise RuntimeError(f"unsupported topology: {topology}")
    return {
        "prod": clean_prod,
        "staging": clean_staging,
        "shadow": clean_shadow,
    }


def _ensure_business_password(values: dict[str, str], *, write_env: bool, env_path: Path) -> str:
    password = (values.get("PHASE9_BUSINESS_DB_PASSWORD") or "").strip()
    if password:
        return password
    password = _strong_password(24)
    values["PHASE9_BUSINESS_DB_PASSWORD"] = password
    if write_env:
        env_path.parent.mkdir(parents=True, exist_ok=True)
        env_path.write_text(_render(values), encoding="utf-8")
    return password


def _local_env_updates(
    values: dict[str, str],
    *,
    remote_env: dict[str, str],
    topology: str,
    role_name: str,
    prod_db_name: str,
    staging_db_name: str,
    shadow_db_name: str,
    password: str,
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    db_targets = _resolve_db_targets(
        topology=topology,
        remote_env=remote_env,
        prod_db_name=prod_db_name,
        staging_db_name=staging_db_name,
        shadow_db_name=shadow_db_name,
    )
    host = (remote_env.get("POSTGRES_HOST") or "db").strip() or "db"
    port = (remote_env.get("POSTGRES_PORT") or "5432").strip() or "5432"
    dsn_updates = {
        "PHASE9_PROD_DB_DSN": _build_dsn(
            role_name=role_name,
            password=password,
            host=host,
            port=port,
            db_name=db_targets["prod"],
        ),
        "PHASE9_STAGING_DB_DSN": _build_dsn(
            role_name=role_name,
            password=password,
            host=host,
            port=port,
            db_name=db_targets["staging"],
        ),
        "PHASE9_SHADOW_DB_DSN": _build_dsn(
            role_name=role_name,
            password=password,
            host=host,
            port=port,
            db_name=db_targets["shadow"],
        ),
    }
    masked_updates = {key: _mask_dsn(value) for key, value in dsn_updates.items()}
    write_updates = {"PHASE9_BUSINESS_DB_PASSWORD": password, **dsn_updates}
    return db_targets, write_updates, masked_updates


def _grant_preview_sql(*, role_name: str, db_name: str) -> list[str]:
    table_list = ", ".join(_sql_ident(name) for name in BUSINESS_TABLES)
    read_table_list = ", ".join(_sql_ident(name) for name in BUSINESS_READ_TABLES)
    return [
        f"grant connect on database {_sql_ident(db_name)} to {_sql_ident(role_name)};",
        f"grant usage on schema public to {_sql_ident(role_name)};",
        f"grant select, insert, update, delete on table {table_list} to {_sql_ident(role_name)};",
        f"grant select on table {read_table_list} to {_sql_ident(role_name)};",
        *_business_role_rls_policy_preview_sql(role_name=role_name),
    ]


def _business_role_rls_policy_preview_sql(*, role_name: str) -> list[str]:
    statements: list[str] = []
    for table_name in BUSINESS_TABLES:
        statements.extend(
            [
                f"drop policy if exists costflow_business_all on public.{_sql_ident(table_name)};",
                (
                    f"create policy costflow_business_all on public.{_sql_ident(table_name)} "
                    f"for all to {_sql_ident(role_name)} using (true) with check (true);"
                ),
            ]
        )
    for table_name in BUSINESS_READ_TABLES:
        if table_name in BUSINESS_TABLES:
            continue
        statements.extend(
            [
                f"drop policy if exists costflow_business_select on public.{_sql_ident(table_name)};",
                (
                    f"create policy costflow_business_select on public.{_sql_ident(table_name)} "
                    f"for select to {_sql_ident(role_name)} using (true);"
                ),
            ]
        )
    return statements


def _restore_preview(compose_file: str, *, shadow_db_name: str) -> str:
    quoted_compose = shlex.quote(compose_file)
    quoted_shadow = shlex.quote(shadow_db_name)
    return (
        "cat <backup.dump> | "
        f"docker compose -f {quoted_compose} exec -T db "
        f"pg_restore -U postgres -d {quoted_shadow} --clean --if-exists --no-owner"
    )


def build_report(
    values: dict[str, str],
    *,
    topology: str,
    role_name: str,
    prod_db_name: str,
    staging_db_name: str,
    shadow_db_name: str,
    env_path: Path,
    include_password: bool = False,
) -> dict[str, Any]:
    remote_env = _remote_env(values)
    compose_file = (values.get("PHASE9_SERVER_COMPOSE_FILE") or "docker-compose.yml").strip()
    existing_databases = _remote_database_names(values, compose_file)
    role_exists = _remote_role_exists(values, compose_file, role_name=role_name)
    backup = _backup_status(values)
    report: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(),
        "env_path": str(env_path),
        "topology": topology or "",
        "supported_topologies": [
            {"name": name, "description": description}
            for name, description in SUPPORTED_TOPOLOGIES.items()
        ],
        "remote": {
            "postgres_host": (remote_env.get("POSTGRES_HOST") or "db").strip() or "db",
            "postgres_port": (remote_env.get("POSTGRES_PORT") or "5432").strip() or "5432",
            "postgres_db": (remote_env.get("POSTGRES_DB") or "postgres").strip() or "postgres",
            "existing_databases": existing_databases,
            "business_role": role_name,
            "business_role_exists": role_exists,
            "business_db_dsn_in_remote_env": bool((remote_env.get("BUSINESS_DB_DSN") or "").strip()),
            "backup": backup,
        },
    }
    if not topology:
        report["plan"] = {
            "ready_for_apply": False,
            "reason": "topology not selected; inspection only",
        }
        return report
    password = _ensure_business_password(values, write_env=include_password, env_path=env_path)
    db_targets, write_updates, masked_updates = _local_env_updates(
        values,
        remote_env=remote_env,
        topology=topology,
        role_name=role_name,
        prod_db_name=prod_db_name,
        staging_db_name=staging_db_name,
        shadow_db_name=shadow_db_name,
        password=password,
    )
    pending_databases = [name for name in db_targets.values() if name not in existing_databases]
    report["plan"] = {
        "ready_for_apply": True,
        "role_name": role_name,
        "target_databases": db_targets,
        "create_role": not role_exists,
        "create_databases": pending_databases,
        "local_env_updates": masked_updates,
        "grant_preview": {
            db_name: _grant_preview_sql(role_name=role_name, db_name=db_name)
            for db_name in dict.fromkeys(db_targets.values())
        },
        "shadow_restore_preview": _restore_preview(
            compose_file,
            shadow_db_name=db_targets["shadow"],
        ),
    }
    if include_password:
        report["plan"]["local_env_password_written"] = True
    else:
        report["plan"]["local_env_password_written"] = False
    report["_secret_write_updates"] = write_updates
    return report


def _write_local_env(env_path: Path, values: dict[str, str], updates: dict[str, str]) -> None:
    values.update(updates)
    env_path.parent.mkdir(parents=True, exist_ok=True)
    env_path.write_text(_render(values), encoding="utf-8")


def _apply_role(values: dict[str, str], *, compose_file: str, role_name: str, password: str) -> None:
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    sql = (
        "do $$ begin "
        f"if not exists (select 1 from pg_roles where rolname = {_sql_literal(role_name)}) then "
        f"create role {_sql_ident(role_name)} login password {_sql_literal(password)}; "
        "else "
        f"alter role {_sql_ident(role_name)} login password {_sql_literal(password)}; "
        "end if; end $$;"
    )
    _run_remote_capture(values, f"cd {shlex.quote(server_dir)} && {_psql_cmd(compose_file, sql)}")


def _apply_database_creation(values: dict[str, str], *, compose_file: str, db_name: str) -> None:
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    sql = f"create database {_sql_ident(db_name)};"
    _run_remote_capture(values, f"cd {shlex.quote(server_dir)} && {_psql_cmd(compose_file, sql)}")


def _apply_database_grants(
    values: dict[str, str],
    *,
    compose_file: str,
    role_name: str,
    db_name: str,
) -> tuple[list[str], list[str]]:
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    managed_tables = tuple(dict.fromkeys((*BUSINESS_TABLES, *BUSINESS_READ_TABLES)))
    existing_tables_sql = (
        "select tablename from pg_tables "
        "where schemaname = 'public' and tablename in ("
        + ", ".join(_sql_literal(name) for name in managed_tables)
        + ") order by tablename;"
    )
    output = _run_remote_capture(
        values,
        f"cd {shlex.quote(server_dir)} && {_psql_cmd(compose_file, existing_tables_sql, database=db_name)}",
    )
    existing_tables = [line.strip() for line in output.splitlines() if line.strip()]
    _run_remote_capture(
        values,
        f"cd {shlex.quote(server_dir)} && {_psql_cmd(compose_file, f'grant connect on database {_sql_ident(db_name)} to {_sql_ident(role_name)};')}",
    )
    _run_remote_capture(
        values,
        f"cd {shlex.quote(server_dir)} && {_psql_cmd(compose_file, f'grant usage on schema public to {_sql_ident(role_name)};', database=db_name)}",
    )
    writable_tables = [name for name in BUSINESS_TABLES if name in existing_tables]
    readable_tables = [name for name in BUSINESS_READ_TABLES if name in existing_tables]
    if writable_tables:
        table_list = ", ".join(_sql_ident(name) for name in writable_tables)
        grant_sql = (
            f"grant select, insert, update, delete on table {table_list} to {_sql_ident(role_name)};"
        )
        _run_remote_capture(
            values,
            f"cd {shlex.quote(server_dir)} && {_psql_cmd(compose_file, grant_sql, database=db_name)}",
        )
    if readable_tables:
        read_table_list = ", ".join(_sql_ident(name) for name in readable_tables)
        read_grant_sql = f"grant select on table {read_table_list} to {_sql_ident(role_name)};"
        _run_remote_capture(
            values,
            f"cd {shlex.quote(server_dir)} && {_psql_cmd(compose_file, read_grant_sql, database=db_name)}",
        )
    _apply_business_role_rls_policies(
        values,
        compose_file=compose_file,
        role_name=role_name,
        db_name=db_name,
        writable_tables=writable_tables,
        readable_tables=readable_tables,
    )
    pending = [name for name in managed_tables if name not in existing_tables]
    return [*writable_tables, *readable_tables], pending


def _apply_business_role_rls_policies(
    values: dict[str, str],
    *,
    compose_file: str,
    role_name: str,
    db_name: str,
    writable_tables: list[str],
    readable_tables: list[str],
) -> None:
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    statements: list[str] = []
    for table_name in writable_tables:
        statements.extend(
            [
                f"drop policy if exists costflow_business_all on public.{_sql_ident(table_name)};",
                (
                    f"create policy costflow_business_all on public.{_sql_ident(table_name)} "
                    f"for all to {_sql_ident(role_name)} using (true) with check (true);"
                ),
            ]
        )
    for table_name in readable_tables:
        if table_name in writable_tables:
            continue
        statements.extend(
            [
                f"drop policy if exists costflow_business_select on public.{_sql_ident(table_name)};",
                (
                    f"create policy costflow_business_select on public.{_sql_ident(table_name)} "
                    f"for select to {_sql_ident(role_name)} using (true);"
                ),
            ]
        )
    if not statements:
        return
    sql = "\n".join(statements)
    _run_remote_capture(
        values,
        f"cd {shlex.quote(server_dir)} && {_psql_cmd(compose_file, sql, database=db_name)}",
    )


def _verify_role_login(
    values: dict[str, str],
    *,
    compose_file: str,
    role_name: str,
    password: str,
    db_name: str,
) -> None:
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    command = _docker_cmd(
        "compose -f "
        f"{shlex.quote(compose_file)} exec -T db "
        f"env PGPASSWORD={shlex.quote(password)} "
        f"psql -h 127.0.0.1 -U {shlex.quote(role_name)} -d {shlex.quote(db_name)} "
        "-Atqc \"select current_database();\""
    )
    output = _run_remote_capture(values, f"cd {shlex.quote(server_dir)} && {command}")
    if output.strip() != db_name:
        raise RuntimeError(f"role login verification returned {output!r} for {db_name}")


def apply_report(
    values: dict[str, str],
    report: dict[str, Any],
    *,
    env_path: Path,
) -> list[StepResult]:
    if not report.get("topology"):
        raise RuntimeError("topology is required for apply")
    secret_updates = dict(report.get("_secret_write_updates") or {})
    if not secret_updates:
        raise RuntimeError("secret env updates are missing from plan")
    compose_file = (values.get("PHASE9_SERVER_COMPOSE_FILE") or "docker-compose.yml").strip()
    role_name = str(report["plan"]["role_name"])
    password = str(secret_updates["PHASE9_BUSINESS_DB_PASSWORD"])
    db_targets = dict(report["plan"]["target_databases"])
    steps: list[StepResult] = []

    _apply_role(values, compose_file=compose_file, role_name=role_name, password=password)
    steps.append(_step("postgres:role", "pass", f"role {role_name} created or password rotated"))

    existing_databases = set(report["remote"]["existing_databases"])
    for db_name in dict.fromkeys(db_targets.values()):
        if db_name not in existing_databases:
            _apply_database_creation(values, compose_file=compose_file, db_name=db_name)
            steps.append(_step("postgres:create_db", "pass", f"database {db_name} created"))
        else:
            steps.append(_step("postgres:create_db", "skip", f"database {db_name} already exists"))
        granted_tables, pending_tables = _apply_database_grants(
            values,
            compose_file=compose_file,
            role_name=role_name,
            db_name=db_name,
        )
        detail = (
            f"{db_name}: granted schema/db access"
            if not granted_tables
            else f"{db_name}: granted table access for {', '.join(granted_tables)}"
        )
        steps.append(_step("postgres:grant", "pass", detail))
        if pending_tables:
            steps.append(
                _step(
                    "postgres:grant_pending",
                    "warn",
                    f"{db_name}: tables not present yet, rerun after migrations: {', '.join(pending_tables)}",
                )
            )
        _verify_role_login(
            values,
            compose_file=compose_file,
            role_name=role_name,
            password=password,
            db_name=db_name,
        )
        steps.append(_step("postgres:verify_login", "pass", f"role {role_name} can connect to {db_name}"))
    _write_local_env(env_path, values, secret_updates)
    steps.append(_step("env:write", "pass", "local Phase 9 secret env updated with DB password and DSNs"))
    return steps


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--topology", choices=tuple(SUPPORTED_TOPOLOGIES), default="")
    parser.add_argument("--role-name", default=DEFAULT_ROLE_NAME)
    parser.add_argument("--prod-db-name", default="")
    parser.add_argument("--staging-db-name", default="")
    parser.add_argument("--shadow-db-name", default="")
    parser.add_argument("--write-env", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)

    values = _parse_env(args.path)
    report = build_report(
        values,
        topology=args.topology,
        role_name=str(args.role_name or "").strip() or DEFAULT_ROLE_NAME,
        prod_db_name=args.prod_db_name,
        staging_db_name=args.staging_db_name,
        shadow_db_name=args.shadow_db_name,
        env_path=args.path,
        include_password=args.write_env,
    )
    steps: list[StepResult] = [
        _step("inspect:remote_env", "pass", "read remote postgres env and topology state"),
        _step("inspect:databases", "pass", "read remote non-template databases"),
        _step("inspect:backup", "pass", "read remote backup readiness"),
    ]
    if args.apply:
        steps.extend(apply_report(values, report, env_path=args.path))
    elif args.write_env:
        secret_updates = dict(report.get("_secret_write_updates") or {})
        if secret_updates:
            _write_local_env(args.path, values, secret_updates)
            steps.append(
                _step(
                    "env:write",
                    "pass",
                    "local Phase 9 secret env updated with DB password and DSN plan",
                )
            )
        else:
            steps.append(_step("env:write", "skip", "topology not selected; no DSN plan written"))
    else:
        steps.append(_step("apply", "skip", "inspection/dry-run only"))

    output = {
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "apply" if args.apply else ("write-env" if args.write_env else "inspect"),
        "topology": args.topology,
        "steps": [asdict(step) for step in steps],
        "report": {key: value for key, value in report.items() if key != "_secret_write_updates"},
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
