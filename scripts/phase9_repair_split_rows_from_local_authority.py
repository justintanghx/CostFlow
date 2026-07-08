"""Repair Phase 9 production split_rows drift from the local authority DB.

Default mode is dry-run. Apply mode requires an explicit confirmation phrase
because it writes production business data.
"""

from __future__ import annotations

import argparse
import json
import shlex
import sqlite3
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from phase9_final_data_invariants import (  # noqa: E402
    DEFAULT_ARTIFACT_DIR,
    DEFAULT_LOCAL_DB,
    TableSpec,
    _canonical_row,
    _database_from_dsn,
    _local_rows,
    _remote_rows,
    _row_key,
    _row_key_token,
)
from phase9_postgres_prepare import _docker_cmd, _ssh_base  # noqa: E402
from phase9_prepare_env import DEFAULT_ENV_PATH, _parse_env  # noqa: E402

CONFIRM_PHRASE = "apply-local-authority-split-rows"

SPLIT_ROW_AUTHORITY_SPEC = TableSpec(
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
        "split_basis",
        "warning_flags",
    ),
    ("row_id",),
    numeric_columns=("record_id", "level", "sort_order", "split_amount"),
    amount_columns=("split_amount",),
)


@dataclass(frozen=True)
class SplitRowRepair:
    row_key: dict[str, Any]
    differing_columns: tuple[str, ...]
    local: dict[str, Any]
    remote: dict[str, Any]
    sql: str


def _sql_ident(value: str) -> str:
    return '"' + str(value or "").replace('"', '""') + '"'


def _sql_literal(value: Any) -> str:
    if value is None:
        return "null"
    return "'" + str(value).replace("'", "''") + "'"


def _repair_sql(row_key: dict[str, Any], local_values: dict[str, Any], columns: tuple[str, ...]) -> str:
    assignments = ", ".join(
        f"{_sql_ident(column)} = {_sql_literal(local_values[column])}" for column in columns
    )
    return (
        f"update public.split_rows set {assignments} "
        f"where coalesce({_sql_ident('org_id')}, '') = 'local' "
        f"and coalesce({_sql_ident('is_deleted')}, 0) = 0 "
        f"and {_sql_ident('row_id')} = {_sql_literal(row_key['row_id'])};"
    )


def build_repairs(
    *,
    local_rows: list[dict[str, Any]],
    remote_rows: list[dict[str, Any]],
    spec: TableSpec = SPLIT_ROW_AUTHORITY_SPEC,
) -> tuple[SplitRowRepair, ...]:
    local_by_key = {_row_key_token(row, spec=spec): row for row in local_rows}
    remote_by_key = {_row_key_token(row, spec=spec): row for row in remote_rows}
    repairs: list[SplitRowRepair] = []
    for key in sorted(set(local_by_key) | set(remote_by_key)):
        local = local_by_key.get(key)
        remote = remote_by_key.get(key)
        if local is None or remote is None:
            continue
        local_canonical = _canonical_row(local, spec=spec)
        remote_canonical = _canonical_row(remote, spec=spec)
        differing_columns = tuple(
            column
            for column in spec.columns
            if column not in spec.order_by
            and local_canonical.get(column, "") != remote_canonical.get(column, "")
        )
        if not differing_columns:
            continue
        row_key = _row_key(local, spec=spec)
        local_values = {column: local.get(column) for column in differing_columns}
        remote_values = {column: remote.get(column) for column in differing_columns}
        repairs.append(
            SplitRowRepair(
                row_key=row_key,
                differing_columns=differing_columns,
                local=local_values,
                remote=remote_values,
                sql=_repair_sql(row_key, local_values, differing_columns),
            )
        )
    return tuple(repairs)


def _apply_repairs(values: dict[str, str], *, database: str, repairs: tuple[SplitRowRepair, ...]) -> None:
    compose_file = (values.get("PHASE9_SERVER_COMPOSE_FILE") or "docker-compose.yml").strip()
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    if not server_dir:
        raise RuntimeError("PHASE9_SERVER_SUPABASE_DIR is missing")
    sql = "begin;\n" + "\n".join(repair.sql for repair in repairs) + "\ncommit;\n"
    command = (
        f"cd {shlex.quote(server_dir)} && "
        + _docker_cmd(
            "compose -f "
            f"{shlex.quote(compose_file)} exec -T db "
            f"psql -U postgres -d {shlex.quote(database)} -v ON_ERROR_STOP=1 -q"
        )
    )
    completed = subprocess.run(
        [*_ssh_base(values), command],
        input=sql,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout or "split row repair failed").strip())


def build_report(
    *,
    local_db: Path,
    env_file: Path,
    target: str,
    apply: bool = False,
    confirm: str = "",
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
        local_rows = _local_rows(conn, SPLIT_ROW_AUTHORITY_SPEC)
    finally:
        conn.close()
    remote_rows = _remote_rows(values, database=database, spec=SPLIT_ROW_AUTHORITY_SPEC)
    repairs = build_repairs(local_rows=local_rows, remote_rows=remote_rows)
    if apply and confirm != CONFIRM_PHRASE:
        raise RuntimeError(f"--confirm-production-write must be {CONFIRM_PHRASE!r}")
    if apply and repairs:
        _apply_repairs(values, database=database, repairs=repairs)
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "apply" if apply else "dry-run",
        "target": target,
        "database": database,
        "local_db": str(local_db),
        "repair_count": len(repairs),
        "repairs": [asdict(repair) for repair in repairs],
        "ready_after_apply_expected": len(repairs) > 0,
        "notes": [
            "Local SQLite is the Phase 9A business authority.",
            "Dry-run mode does not write production data.",
            "Apply mode only updates split_rows fields that differ from local authority.",
        ],
    }


def _write_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--local-db", type=Path, default=DEFAULT_LOCAL_DB)
    parser.add_argument("--target", choices=("prod", "staging", "shadow"), default="prod")
    parser.add_argument("--timestamp", default="")
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm-production-write", default="")
    args = parser.parse_args(argv)

    report = build_report(
        local_db=args.local_db,
        env_file=args.env_file,
        target=args.target,
        apply=args.apply,
        confirm=args.confirm_production_write,
    )
    timestamp = args.timestamp or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    output_path = args.json_out or (
        DEFAULT_ARTIFACT_DIR / f"phase9_split_rows_authority_repair_{timestamp}.json"
    )
    _write_report(output_path, report)
    print(output_path)
    return 0 if not args.apply or report["repair_count"] >= 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
