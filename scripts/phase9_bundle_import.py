"""Import a verified Phase 9 cloud-migration bundle into remote Postgres.

Default mode is a dry-run plan. Real writes require ``--apply``; production
replacement additionally requires ``--i-understand-production-replace``.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from costflow.services.cloud_migration_bundle_verify import (  # noqa: E402
    verify_cloud_migration_bundle,
)
from phase9_postgres_prepare import _docker_cmd, _psql_cmd, _ssh_base  # noqa: E402
from phase9_prepare_env import DEFAULT_ENV_PATH, _parse_env  # noqa: E402

TARGET_DSN_ENV = {
    "staging": "PHASE9_STAGING_DB_DSN",
    "shadow": "PHASE9_SHADOW_DB_DSN",
    "prod": "PHASE9_PROD_DB_DSN",
}

APPROVED_IMPORT_TABLES = {
    "ai_cost_analysis",
    "business_revisions",
    "cell_state",
    "cloud_audit_log",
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
    "cloud_source_batches",
    "cloud_user_column_preferences",
    "cloud_user_project_permissions",
    "cloud_vendor_mapping",
    "cloud_vendor_master",
    "cloud_worker_master",
    "source_transactions",
    "split_rows",
}

SOURCE_TARGET_OVERRIDES = {
    "flow_transactions": "source_transactions",
    "split_rows": "split_rows",
}

NON_IMPORTABLE_EVIDENCE_TABLES = {
    "adjustment_log",
    "audit_log",
    "cloud_profiles",
    "cloud_user_roles",
    "conflict_log",
    "data_source_meta",
    "schema_meta",
    "sync_queue",
    "sync_runtime",
    "sync_state",
}


@dataclass(frozen=True)
class ImportTablePlan:
    source_table: str
    target_table: str
    file_name: str
    row_count: int
    import_columns: tuple[str, ...]
    target_column_types: dict[str, str]
    skipped_columns: tuple[str, ...]
    status: str
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class BundleImportPlan:
    generated_at: str
    target: str
    database: str
    manifest_path: str
    apply: bool
    replace: bool
    ready: bool
    issues: tuple[str, ...]
    tables: tuple[ImportTablePlan, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "target": self.target,
            "database": self.database,
            "manifest_path": self.manifest_path,
            "apply": self.apply,
            "replace": self.replace,
            "ready": self.ready,
            "issues": list(self.issues),
            "tables": [asdict(item) for item in self.tables],
        }


def _sql_ident(value: str) -> str:
    return '"' + str(value or "").replace('"', '""') + '"'


_EMPTY_STRING_NULL_TYPES = {
    "bigint",
    "boolean",
    "date",
    "double precision",
    "integer",
    "numeric",
    "real",
    "smallint",
    "timestamp with time zone",
    "timestamp without time zone",
    "uuid",
}
_NUMERIC_TYPES = {"double precision", "numeric", "real"}
_NUMERIC_WITH_GROUPING_RE = re.compile(r"^[+-]?\d{1,3}(,\d{3})+(\.\d+)?$")


def _sql_literal(value: Any, *, column_type: str = "") -> str:
    if value is None:
        return "NULL"
    clean_column_type = str(column_type or "").strip().lower()
    if value == "" and clean_column_type in _EMPTY_STRING_NULL_TYPES:
        return "NULL"
    if isinstance(value, str) and clean_column_type in _NUMERIC_TYPES:
        stripped = value.strip()
        if _NUMERIC_WITH_GROUPING_RE.fullmatch(stripped):
            value = stripped.replace(",", "")
    if isinstance(value, dict) and set(value) == {"__bytes_hex__"}:
        return "'\\\\x" + str(value["__bytes_hex__"]).replace("'", "''") + "'"
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return "'" + str(value).replace("'", "''") + "'"


def _database_from_dsn(dsn: str) -> str:
    parsed = urlparse(str(dsn or "").strip())
    database = unquote((parsed.path or "").lstrip("/")).strip()
    if not database:
        raise RuntimeError("target DSN does not include a database name")
    return database


def _target_for_entry(entry: dict[str, Any]) -> str:
    source_table = str(entry.get("table_name") or "").strip()
    cloud_target = str(entry.get("cloud_target") or "").strip()
    if source_table in SOURCE_TARGET_OVERRIDES:
        return SOURCE_TARGET_OVERRIDES[source_table]
    if cloud_target in APPROVED_IMPORT_TABLES:
        return cloud_target
    return ""


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            clean = line.strip()
            if not clean:
                continue
            payload = json.loads(clean)
            if not isinstance(payload, dict):
                raise ValueError(f"{path}:{line_number} is not a JSON object")
            rows.append(payload)
    return rows


def _row_columns(rows: list[dict[str, Any]]) -> tuple[str, ...]:
    columns: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for key in row:
            clean = str(key or "").strip()
            if clean and clean not in seen:
                seen.add(clean)
                columns.append(clean)
    return tuple(columns)


def _remote_table_columns(
    values: dict[str, str],
    *,
    database: str,
    table_names: set[str],
) -> dict[str, tuple[str, ...]]:
    if not table_names:
        return {}
    compose_file = (values.get("PHASE9_SERVER_COMPOSE_FILE") or "docker-compose.yml").strip()
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    if not server_dir:
        raise RuntimeError("PHASE9_SERVER_SUPABASE_DIR is missing")
    table_literals = ", ".join(_sql_literal(name) for name in sorted(table_names))
    sql = (
        "select table_name || '|' || string_agg(column_name, ',' order by ordinal_position) "
        "from information_schema.columns "
        "where table_schema = 'public' "
        f"and table_name in ({table_literals}) "
        "group by table_name order by table_name;"
    )
    command = f"cd {shlex.quote(server_dir)} && {_psql_cmd(compose_file, sql, database=database)}"
    completed = subprocess.run(
        [*_ssh_base(values), command],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout or "remote column inspect failed").strip())
    result: dict[str, tuple[str, ...]] = {}
    for line in (completed.stdout or "").splitlines():
        table_name, sep, columns = line.partition("|")
        if sep:
            result[table_name.strip()] = tuple(col for col in columns.split(",") if col)
    return result


def _remote_table_column_types(
    values: dict[str, str],
    *,
    database: str,
    table_names: set[str],
) -> dict[str, dict[str, str]]:
    if not table_names:
        return {}
    compose_file = (values.get("PHASE9_SERVER_COMPOSE_FILE") or "docker-compose.yml").strip()
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    if not server_dir:
        raise RuntimeError("PHASE9_SERVER_SUPABASE_DIR is missing")
    table_literals = ", ".join(_sql_literal(name) for name in sorted(table_names))
    sql = (
        "select table_name || '|' || column_name || '|' || data_type "
        "from information_schema.columns "
        "where table_schema = 'public' "
        f"and table_name in ({table_literals}) "
        "order by table_name, ordinal_position;"
    )
    command = f"cd {shlex.quote(server_dir)} && {_psql_cmd(compose_file, sql, database=database)}"
    completed = subprocess.run(
        [*_ssh_base(values), command],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout or "remote column type inspect failed").strip())
    result: dict[str, dict[str, str]] = {}
    for line in (completed.stdout or "").splitlines():
        table_name, sep, rest = line.partition("|")
        column_name, sep2, data_type = rest.partition("|")
        if sep and sep2:
            result.setdefault(table_name.strip(), {})[column_name.strip()] = data_type.strip()
    return result


def build_import_plan(
    manifest_path: Path,
    *,
    target: str,
    database: str,
    remote_columns: dict[str, tuple[str, ...]],
    remote_column_types: dict[str, dict[str, str]] | None = None,
    apply: bool,
    replace: bool,
    ignore_non_importable_evidence_tables: bool = False,
) -> BundleImportPlan:
    verification = verify_cloud_migration_bundle(str(manifest_path))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    base_dir = manifest_path.parent
    issues: list[str] = []
    if not verification.ok:
        issues.extend(verification.issues)
    if str(manifest.get("bundle_kind") or "").strip() != "inventory":
        issues.append("only inventory bundles are accepted for Phase 9 import")

    table_plans: list[ImportTablePlan] = []
    clean_remote_column_types = remote_column_types or {}
    for entry in manifest.get("tables") or []:
        if not isinstance(entry, dict):
            issues.append("manifest contains a non-object table entry")
            continue
        source_table = str(entry.get("table_name") or "").strip()
        file_name = str(entry.get("file_name") or "").strip()
        target_table = _target_for_entry(entry)
        if not target_table:
            status = "ignored" if (
                ignore_non_importable_evidence_tables
                and source_table in NON_IMPORTABLE_EVIDENCE_TABLES
            ) else "blocked"
            table_plans.append(
                ImportTablePlan(
                    source_table=source_table,
                    target_table="",
                    file_name=file_name,
                    row_count=int(entry.get("row_count") or 0),
                    import_columns=(),
                    target_column_types={},
                    skipped_columns=(),
                    status=status,
                    issues=("no approved direct target mapping",),
                )
            )
            continue
        if target_table not in APPROVED_IMPORT_TABLES:
            table_plans.append(
                ImportTablePlan(
                    source_table=source_table,
                    target_table=target_table,
                    file_name=file_name,
                    row_count=int(entry.get("row_count") or 0),
                    import_columns=(),
                    target_column_types={},
                    skipped_columns=(),
                    status="blocked",
                    issues=("target table is not in the approved import whitelist",),
                )
            )
            continue
        target_columns = remote_columns.get(target_table)
        if not target_columns:
            table_plans.append(
                ImportTablePlan(
                    source_table=source_table,
                    target_table=target_table,
                    file_name=file_name,
                    row_count=int(entry.get("row_count") or 0),
                    import_columns=(),
                    target_column_types={},
                    skipped_columns=(),
                    status="blocked",
                    issues=("target table does not exist in remote public schema",),
                )
            )
            continue
        rows = _load_jsonl(base_dir / file_name)
        source_columns = _row_columns(rows)
        import_columns = tuple(col for col in target_columns if col in source_columns)
        skipped_columns = tuple(col for col in source_columns if col not in set(target_columns))
        table_issues: list[str] = []
        if rows and not import_columns:
            table_issues.append("no source columns match target table columns")
        table_plans.append(
            ImportTablePlan(
                source_table=source_table,
                target_table=target_table,
                file_name=file_name,
                row_count=len(rows),
                import_columns=import_columns,
                target_column_types={
                    col: str(clean_remote_column_types.get(target_table, {}).get(col) or "")
                    for col in import_columns
                },
                skipped_columns=skipped_columns,
                status="blocked" if table_issues else "ready",
                issues=tuple(table_issues),
            )
        )

    for table in table_plans:
        if table.status == "blocked":
            issues.append(f"{table.source_table}: {'; '.join(table.issues)}")
    return BundleImportPlan(
        generated_at=datetime.now(UTC).isoformat(),
        target=target,
        database=database,
        manifest_path=str(manifest_path),
        apply=apply,
        replace=replace,
        ready=not issues,
        issues=tuple(issues),
        tables=tuple(table_plans),
    )


def render_import_sql(plan: BundleImportPlan) -> str:
    if not plan.ready:
        raise RuntimeError("cannot render import SQL for a blocked plan")
    manifest_path = Path(plan.manifest_path)
    base_dir = manifest_path.parent
    lines = [
        "\\set ON_ERROR_STOP on",
        "begin;",
    ]
    ready_tables = [table for table in plan.tables if table.status == "ready"]
    if plan.replace:
        for table in ready_tables:
            lines.append(f"delete from public.{_sql_ident(table.target_table)};")
    for table in ready_tables:
        if not table.import_columns:
            continue
        rows = _load_jsonl(base_dir / table.file_name)
        columns_sql = ", ".join(_sql_ident(col) for col in table.import_columns)
        for row in rows:
            values_sql = ", ".join(
                _sql_literal(row.get(col), column_type=table.target_column_types.get(col, ""))
                for col in table.import_columns
            )
            lines.append(
                f"insert into public.{_sql_ident(table.target_table)} ({columns_sql}) "
                f"values ({values_sql});"
            )
    lines.append("commit;")
    return "\n".join(lines) + "\n"


def _execute_remote_sql(values: dict[str, str], *, database: str, sql: str) -> None:
    compose_file = (values.get("PHASE9_SERVER_COMPOSE_FILE") or "docker-compose.yml").strip()
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    command = (
        f"cd {shlex.quote(server_dir)} && "
        f"cat | {_docker_cmd(f'compose -f {shlex.quote(compose_file)} exec -T db psql -U postgres -d {shlex.quote(database)}')}"
    )
    completed = subprocess.run(
        [*_ssh_base(values), command],
        input=sql,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=900,
    )
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout or "remote import failed").strip())


def _write_report(path: Path | None, plan: BundleImportPlan) -> None:
    if not path:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--target", choices=tuple(TARGET_DSN_ENV), required=True)
    parser.add_argument("--replace", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--i-understand-production-replace", action="store_true")
    parser.add_argument(
        "--ignore-non-importable-evidence-tables",
        action="store_true",
        help="Mark local runtime/evidence tables as ignored instead of blocking the import plan.",
    )
    args = parser.parse_args(argv)

    values = _parse_env(args.env_file)
    dsn_key = TARGET_DSN_ENV[args.target]
    dsn = (values.get(dsn_key) or "").strip()
    if not dsn:
        raise SystemExit(f"{dsn_key} is missing")
    if args.target == "prod" and args.apply and args.replace and not args.i_understand_production_replace:
        raise SystemExit("production replace requires --i-understand-production-replace")
    database = _database_from_dsn(dsn)

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    desired_targets = {
        target
        for entry in manifest.get("tables") or []
        if isinstance(entry, dict)
        for target in [_target_for_entry(entry)]
        if target
    }
    remote_columns = _remote_table_columns(values, database=database, table_names=desired_targets)
    remote_column_types = _remote_table_column_types(
        values,
        database=database,
        table_names=desired_targets,
    )
    plan = build_import_plan(
        args.manifest,
        target=args.target,
        database=database,
        remote_columns=remote_columns,
        remote_column_types=remote_column_types,
        apply=args.apply,
        replace=args.replace,
        ignore_non_importable_evidence_tables=args.ignore_non_importable_evidence_tables,
    )
    _write_report(args.json_out, plan)
    print(f"phase9 bundle import target={args.target} database={database}")
    print(f"ready={plan.ready} apply={plan.apply} replace={plan.replace}")
    print(
        "tables ready="
        f"{sum(1 for table in plan.tables if table.status == 'ready')}/{len(plan.tables)} "
        f"ignored={sum(1 for table in plan.tables if table.status == 'ignored')}"
    )
    if not plan.ready:
        for issue in plan.issues[:20]:
            print(f"BLOCKER: {issue}")
        return 1 if args.apply else 0
    if args.apply:
        _execute_remote_sql(values, database=database, sql=render_import_sql(plan))
        print("remote import applied")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
