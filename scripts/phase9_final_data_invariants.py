"""Compare Phase 9 local authority data with production by business view.

The script is read-only. It compares the current main-machine SQLite database
with production Postgres through the existing SSH + docker compose psql channel
and writes a release-gate artifact.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import shlex
import sqlite3
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from phase9_postgres_prepare import _docker_cmd, _ssh_base  # noqa: E402
from phase9_prepare_env import DEFAULT_ENV_PATH, _parse_env  # noqa: E402


def _configure_csv_field_size_limit(maximum: int = sys.maxsize) -> int:
    """Set the largest CSV field limit accepted by this Python runtime."""
    accepted = 0
    rejected = maximum + 1
    while accepted + 1 < rejected:
        candidate = (accepted + rejected) // 2
        try:
            csv.field_size_limit(candidate)
        except OverflowError:
            rejected = candidate
        else:
            accepted = candidate
    csv.field_size_limit(accepted)
    return accepted


_configure_csv_field_size_limit()

DEFAULT_LOCAL_DB = Path.home() / "AppData" / "Roaming" / "CostFlow" / "costflow.db"
DEFAULT_ARTIFACT_DIR = ROOT / ".planning" / "2026-07-07-cloud-deploy-cutover" / "artifacts"


@dataclass(frozen=True)
class TableSpec:
    name: str
    columns: tuple[str, ...]
    order_by: tuple[str, ...]
    numeric_columns: tuple[str, ...] = ()
    amount_columns: tuple[str, ...] = ()


@dataclass(frozen=True)
class BusinessViewSpec:
    key: str
    tables: tuple[TableSpec, ...]


@dataclass(frozen=True)
class TableInvariant:
    table: str
    ok: bool
    local_rows: int
    remote_rows: int
    local_md5: str
    remote_md5: str
    amount_sums: dict[str, dict[str, str]]
    sample_diffs: tuple[dict[str, Any], ...]
    issues: tuple[str, ...]


@dataclass(frozen=True)
class BusinessViewInvariant:
    ok: bool
    tables: tuple[TableInvariant, ...]
    issues: tuple[str, ...]


BUSINESS_VIEW_SPECS = (
    BusinessViewSpec(
        "project_costs",
        (
            TableSpec(
                "split_rows",
                (
                    "row_id",
                    "record_id",
                    "parent_row_id",
                    "level",
                    "sort_order",
                    "recognized_project_id",
                    "recognized_cost_code",
                    "split_amount",
                    "cost_code",
                    "project_name",
                ),
                ("row_id",),
                numeric_columns=("record_id", "level", "sort_order", "split_amount"),
                amount_columns=("split_amount",),
            ),
            TableSpec(
                "cloud_project_budget_versions",
                (
                    "project_id",
                    "version_id",
                    "budget_amount",
                    "is_current",
                    "summary_row_index",
                    "summary_row_manual",
                ),
                ("project_id", "version_id"),
                numeric_columns=(
                    "budget_amount",
                    "is_current",
                    "summary_row_index",
                    "summary_row_manual",
                ),
                amount_columns=("budget_amount",),
            ),
            TableSpec(
                "cloud_cost_snapshots",
                (
                    "id",
                    "project_id",
                    "budget_version_id",
                    "total_budget",
                    "total_dynamic",
                ),
                ("id",),
                numeric_columns=("total_budget", "total_dynamic"),
                amount_columns=("total_budget", "total_dynamic"),
            ),
            TableSpec(
                "cloud_project_cost_overrides",
                ("project_id", "field_key", "override_value", "default_value_at_edit", "reason"),
                ("project_id", "field_key"),
            ),
        ),
    ),
    BusinessViewSpec(
        "payments",
        (
            TableSpec(
                "split_rows",
                (
                    "row_id",
                    "record_id",
                    "recognized_project_id",
                    "recognized_cost_code",
                    "split_amount",
                    "split_basis",
                    "warning_flags",
                ),
                ("row_id",),
                numeric_columns=("record_id", "split_amount"),
                amount_columns=("split_amount",),
            ),
        ),
    ),
    BusinessViewSpec(
        "indicators",
        (
            TableSpec(
                "cloud_project_master",
                ("project_id", "project_number", "project_name", "source"),
                ("project_id",),
            ),
            TableSpec(
                "cloud_project_profile",
                (
                    "project_id",
                    "project_type",
                    "cost_owner",
                    "latest_progress",
                    "area_type",
                    "house_type",
                    "construction_type",
                    "zone",
                    "occupancy_group",
                    "plot_area",
                    "main_living_area",
                    "main_garage_area",
                    "adu_living_area",
                    "adu_garage_area",
                ),
                ("project_id",),
                numeric_columns=(
                    "plot_area",
                    "main_living_area",
                    "main_garage_area",
                    "adu_living_area",
                    "adu_garage_area",
                ),
                amount_columns=(
                    "plot_area",
                    "main_living_area",
                    "main_garage_area",
                    "adu_living_area",
                    "adu_garage_area",
                ),
            ),
        ),
    ),
    BusinessViewSpec(
        "budgets",
        (
            TableSpec(
                "cloud_project_budget_versions",
                (
                    "project_id",
                    "version_id",
                    "budget_amount",
                    "source_file_name",
                    "source_sheet_name",
                    "is_current",
                ),
                ("project_id", "version_id"),
                numeric_columns=("budget_amount", "is_current"),
                amount_columns=("budget_amount",),
            ),
            TableSpec(
                "cloud_project_budget_tabs",
                ("project_id", "tab_alias", "tab_order"),
                ("project_id",),
                numeric_columns=("tab_order",),
            ),
            TableSpec(
                "cloud_budget_import_batches",
                ("id", "file_name", "file_hash", "project_match_json", "column_match_json"),
                ("id",),
            ),
            TableSpec(
                "cloud_budget_rows",
                (
                    "id",
                    "project_id",
                    "scope_cost_code",
                    "item",
                    "description",
                    "quantity",
                    "unit",
                    "unit_price",
                    "budget_amount",
                    "import_batch_id",
                ),
                ("id",),
                numeric_columns=("quantity", "unit_price", "budget_amount"),
                amount_columns=("budget_amount",),
            ),
        ),
    ),
    BusinessViewSpec(
        "contracts",
        (
            TableSpec(
                "cloud_contract_ledger",
                (
                    "id",
                    "contract_no",
                    "contract_name",
                    "vendor_id",
                    "vendor_name",
                    "contract_amount",
                    "project_id",
                    "contract_type",
                    "contract_status",
                    "contract_kind",
                    "contracting_method",
                    "award_status",
                ),
                ("id",),
                numeric_columns=("contract_amount",),
                amount_columns=("contract_amount",),
            ),
            TableSpec(
                "cloud_contract_ledger_lines",
                ("id", "contract_id", "project_id", "scope_cost_code", "split_amount"),
                ("id",),
                numeric_columns=("split_amount",),
                amount_columns=("split_amount",),
            ),
        ),
    ),
    BusinessViewSpec(
        "report_snapshots",
        (
            TableSpec(
                "cloud_report_versions",
                (
                    "id",
                    "report_type",
                    "scope_type",
                    "scope_key",
                    "period_key",
                    "generated_by",
                    "generated_at",
                ),
                ("id",),
            ),
            TableSpec(
                "cloud_report_revision_versions",
                ("id", "report_version_id", "revision_label", "created_by"),
                ("id",),
            ),
            TableSpec(
                "cloud_report_snapshots",
                ("id", "report_revision_id", "snapshot_json", "created_by"),
                ("id",),
            ),
        ),
    ),
)


def _sql_ident(value: str) -> str:
    return '"' + str(value or "").replace('"', '""') + '"'


def _select_sql(spec: TableSpec) -> str:
    columns = ", ".join(_sql_ident(column) for column in spec.columns)
    order_by = ", ".join(_sql_ident(column) for column in spec.order_by)
    return (
        f"select {columns} from {_sql_ident(spec.name)} "
        "where coalesce(\"org_id\", '') = 'local' and coalesce(\"is_deleted\", 0) = 0 "
        f"order by {order_by}"
    )


def _database_from_dsn(dsn: str) -> str:
    parsed = urlparse(str(dsn or "").strip())
    database = unquote((parsed.path or "").lstrip("/")).strip()
    if not database:
        raise RuntimeError("target DSN does not include a database name")
    return database


def _local_rows(conn: sqlite3.Connection, spec: TableSpec) -> list[dict[str, Any]]:
    conn.row_factory = sqlite3.Row
    rows = conn.execute(_select_sql(spec)).fetchall()
    return [{key: row[key] for key in row.keys()} for row in rows]


def _remote_rows(values: dict[str, str], *, database: str, spec: TableSpec) -> list[dict[str, Any]]:
    compose_file = (values.get("PHASE9_SERVER_COMPOSE_FILE") or "docker-compose.yml").strip()
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    if not server_dir:
        raise RuntimeError("PHASE9_SERVER_SUPABASE_DIR is missing")
    copy_sql = f"copy ({_select_sql(spec)}) to stdout with csv header;"
    command = (
        f"cd {shlex.quote(server_dir)} && "
        + _docker_cmd(
            "compose -f "
            f"{shlex.quote(compose_file)} exec -T db "
            f"psql -U postgres -d {shlex.quote(database)} -q"
        )
    )
    completed = subprocess.run(
        [*_ssh_base(values), command],
        input=copy_sql,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout or "remote invariant query failed").strip())
    return list(csv.DictReader(io.StringIO(completed.stdout or "")))


def _decimal_text(value: Any) -> str:
    if value in (None, ""):
        return "0"
    try:
        parsed = Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return "0"
    return format(parsed.normalize(), "f")


def _canonical_value(value: Any, *, numeric: bool) -> Any:
    if numeric:
        return _decimal_text(value)
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.hex()
    text = str(value).strip()
    if not text:
        return ""
    if text.startswith(("{", "[")):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return text
        return json.dumps(parsed, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return text


def _hash_rows(rows: list[dict[str, Any]], *, spec: TableSpec) -> str:
    digest = hashlib.md5(usedforsecurity=False)
    for row in rows:
        canonical = _canonical_row(row, spec=spec)
        digest.update(json.dumps(canonical, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _canonical_row(row: dict[str, Any] | None, *, spec: TableSpec) -> dict[str, Any]:
    numeric_columns = set(spec.numeric_columns)
    row = row or {}
    return {
        column: _canonical_value(row.get(column), numeric=column in numeric_columns)
        for column in spec.columns
    }


def _row_key(row: dict[str, Any] | None, *, spec: TableSpec) -> dict[str, Any]:
    canonical = _canonical_row(row, spec=spec)
    return {column: canonical.get(column, "") for column in spec.order_by}


def _row_key_token(row: dict[str, Any] | None, *, spec: TableSpec) -> tuple[Any, ...]:
    key = _row_key(row, spec=spec)
    return tuple(key[column] for column in spec.order_by)


def _sample_value(value: Any, *, max_chars: int = 500) -> Any:
    if not isinstance(value, str):
        return value
    if len(value) <= max_chars:
        return value
    return f"{value[:max_chars]}...<truncated {len(value) - max_chars} chars>"


def _sample_diffs(
    local_rows: list[dict[str, Any]],
    remote_rows: list[dict[str, Any]],
    *,
    spec: TableSpec,
    limit: int = 10,
) -> tuple[dict[str, Any], ...]:
    samples: list[dict[str, Any]] = []
    local_by_key = {_row_key_token(row, spec=spec): row for row in local_rows}
    remote_by_key = {_row_key_token(row, spec=spec): row for row in remote_rows}
    all_keys = sorted(set(local_by_key) | set(remote_by_key))
    for index, key in enumerate(all_keys):
        local = local_by_key.get(key)
        remote = remote_by_key.get(key)
        local_canonical = _canonical_row(local, spec=spec)
        remote_canonical = _canonical_row(remote, spec=spec)
        differing_columns = [
            column
            for column in spec.columns
            if local_canonical.get(column, "") != remote_canonical.get(column, "")
        ]
        if not differing_columns:
            continue
        sample = {
            "row_index": index,
            "row_key": _row_key(local or remote, spec=spec),
            "differing_columns": differing_columns,
            "local": {
                column: _sample_value(local_canonical.get(column, ""))
                for column in differing_columns
            },
            "remote": {
                column: _sample_value(remote_canonical.get(column, ""))
                for column in differing_columns
            },
        }
        samples.append(sample)
        if len(samples) >= limit:
            break
    return tuple(samples)


def _amount_sums(rows: list[dict[str, Any]], *, spec: TableSpec) -> dict[str, str]:
    sums: dict[str, Decimal] = {column: Decimal("0") for column in spec.amount_columns}
    for row in rows:
        for column in spec.amount_columns:
            try:
                sums[column] += Decimal(str(row.get(column) or "0").replace(",", "").strip() or "0")
            except (InvalidOperation, ValueError):
                sums[column] += Decimal("0")
    return {column: format(value.normalize(), "f") for column, value in sums.items()}


def compare_table(
    spec: TableSpec,
    *,
    local_rows: list[dict[str, Any]],
    remote_rows: list[dict[str, Any]],
) -> TableInvariant:
    local_md5 = _hash_rows(local_rows, spec=spec)
    remote_md5 = _hash_rows(remote_rows, spec=spec)
    local_amounts = _amount_sums(local_rows, spec=spec)
    remote_amounts = _amount_sums(remote_rows, spec=spec)
    issues: list[str] = []
    if len(local_rows) != len(remote_rows):
        issues.append(f"row count mismatch: local={len(local_rows)} remote={len(remote_rows)}")
    if local_md5 != remote_md5:
        issues.append(f"content hash mismatch: local={local_md5} remote={remote_md5}")
    for column in spec.amount_columns:
        if local_amounts.get(column) != remote_amounts.get(column):
            issues.append(
                f"amount sum mismatch for {column}: "
                f"local={local_amounts.get(column)} remote={remote_amounts.get(column)}"
            )
    return TableInvariant(
        table=spec.name,
        ok=not issues,
        local_rows=len(local_rows),
        remote_rows=len(remote_rows),
        local_md5=local_md5,
        remote_md5=remote_md5,
        amount_sums={
            column: {"local": local_amounts[column], "remote": remote_amounts[column]}
            for column in spec.amount_columns
        },
        sample_diffs=_sample_diffs(local_rows, remote_rows, spec=spec) if issues else (),
        issues=tuple(issues),
    )


def compare_business_views(
    specs: tuple[BusinessViewSpec, ...],
    *,
    local_fetcher,
    remote_fetcher,
) -> dict[str, BusinessViewInvariant]:
    result: dict[str, BusinessViewInvariant] = {}
    for view in specs:
        tables: list[TableInvariant] = []
        issues: list[str] = []
        for table_spec in view.tables:
            try:
                table = compare_table(
                    table_spec,
                    local_rows=local_fetcher(table_spec),
                    remote_rows=remote_fetcher(table_spec),
                )
            except Exception as exc:
                table = TableInvariant(
                    table=table_spec.name,
                    ok=False,
                    local_rows=0,
                    remote_rows=0,
                    local_md5="",
                    remote_md5="",
                    amount_sums={},
                    sample_diffs=(),
                    issues=(str(exc),),
                )
            tables.append(table)
            issues.extend(f"{table.table}: {issue}" for issue in table.issues)
        result[view.key] = BusinessViewInvariant(
            ok=not issues,
            tables=tuple(tables),
            issues=tuple(issues),
        )
    return result


def build_report(
    *,
    local_db: Path,
    env_file: Path,
    target: str,
    previous_artifact: Path | None = None,
) -> dict[str, Any]:
    values = _parse_env(env_file)
    dsn_key = f"PHASE9_{target.upper()}_DB_DSN"
    dsn = (values.get(dsn_key) or "").strip()
    if not dsn:
        raise RuntimeError(f"{dsn_key} is missing")
    database = _database_from_dsn(dsn)
    if not local_db.is_file():
        raise RuntimeError(f"local DB does not exist: {local_db}")
    conn = sqlite3.connect(str(local_db))
    try:
        invariants = compare_business_views(
            BUSINESS_VIEW_SPECS,
            local_fetcher=lambda spec: _local_rows(conn, spec),
            remote_fetcher=lambda spec: _remote_rows(values, database=database, spec=spec),
        )
    finally:
        conn.close()
    business_view_invariants = {
        key: {
            "ok": invariant.ok,
            "tables": [asdict(table) for table in invariant.tables],
            "issues": list(invariant.issues),
        }
        for key, invariant in invariants.items()
    }
    ready = all(invariant.ok for invariant in invariants.values())
    report: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(),
        "ready": ready,
        "target": f"{target}_business_view_invariants",
        "active_db": str(local_db),
        "database": database,
        "coverage": [view.key for view in BUSINESS_VIEW_SPECS],
        "business_view_invariants": business_view_invariants,
        "notes": [
            "Local SQLite and production Postgres are compared by business view.",
            "Each view uses canonicalized row content hashes plus monetary/count aggregates.",
            "Raw workbook/UI snapshot metadata is excluded from the release blocker hash.",
        ],
    }
    if previous_artifact:
        report["previous_artifact"] = str(previous_artifact)
    return report


def _write_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--local-db", type=Path, default=DEFAULT_LOCAL_DB)
    parser.add_argument("--target", choices=("prod", "staging", "shadow"), default="prod")
    parser.add_argument("--timestamp", default="")
    parser.add_argument("--previous-artifact", type=Path, default=None)
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)

    report = build_report(
        local_db=args.local_db,
        env_file=args.env_file,
        target=args.target,
        previous_artifact=args.previous_artifact,
    )
    timestamp = args.timestamp or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    output_path = args.json_out or (
        DEFAULT_ARTIFACT_DIR
        / f"phase9_final_data_invariant_after_split_hash_repair_{timestamp}.json"
    )
    _write_report(output_path, report)
    print(output_path)
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
