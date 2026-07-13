"""Fail-closed planning for the one-time local-to-cloud authority cutover.

This module never opens a target database and never mutates the source SQLite
file.  It binds an explicitly selected source file to its SHA-256, requires an
explicit disposition for every local table, and emits the exact upload,
exclude, tombstone, platform-preservation, and quarantine decisions that a
later staging/production operator must prove before applying anything.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

POLICY_SCHEMA_VERSION = 1
HISTORY_RETENTION_DAYS = 180
QUARANTINE_RETENTION_DAYS = 30

DURABLE_DISPOSITIONS = {"durable_business", "history_180d"}
EXCLUDED_DISPOSITIONS = {
    "derived_rebuild_exclude",
    "local_private_exclude",
    "rebuildable_cache_exclude",
    "schema_runtime_exclude",
    "sync_control_exclude",
}
ALLOWED_DISPOSITIONS = DURABLE_DISPOSITIONS | EXCLUDED_DISPOSITIONS
ALLOWED_CLOUD_ABSENT_ACTIONS = {"preserve", "tombstone"}
ALLOWED_PENDING_PREDICATES = {
    "resolution IS NULL",
    "status IN ('pending', 'retry', 'dead')",
}
ALLOWED_ROW_PREDICATES = {
    "COALESCE(is_user_modified, 0) = 1",
}

# These relations belong to identity, access, operations, diagnostics, or the
# release plane.  The approved cutover explicitly preserves them even when the
# authority SQLite contains an old mirror or no corresponding row.
PROTECTED_CLOUD_TABLES = (
    "cloud_account_requests",
    "cloud_diagnostics",
    "cloud_permission_rules",
    "cloud_profiles",
    "cloud_release_state",
    "cloud_sessions",
    "cloud_user_project_permissions",
    "cloud_user_roles",
)

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class TablePolicy:
    disposition: str
    target_table: str = ""
    cloud_absent_action: str = "preserve"
    timestamp_column: str = ""
    pending_predicate: str = ""
    row_predicate: str = ""
    rebuild_job: str = ""
    reason: str = ""


@dataclass(frozen=True)
class CutoverTablePlan:
    table_name: str
    disposition: str
    target_table: str
    source_rows: int
    selected_rows: int
    selected_content_hash: str
    cloud_absent_action: str
    unresolved_control_rows: int
    upload: bool
    runtime_read_after_cutover: bool
    rebuild_job: str
    reason: str


@dataclass(frozen=True)
class QuarantinePlan:
    source_path: str
    source_sha256: str
    runtime_read_allowed: bool
    retention_days: int
    quarantine_after_parity: bool
    delete_only_after_parity: bool
    purge_after: str


@dataclass(frozen=True)
class FullCloudCutoverPlan:
    generated_at: str
    source_path: str
    source_sha256: str
    table_count: int
    ready: bool
    target_actions_authorized: bool
    blocking_issues: tuple[str, ...]
    protected_cloud_tables: tuple[str, ...]
    tables: tuple[CutoverTablePlan, ...]
    quarantine: QuarantinePlan

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "source_path": self.source_path,
            "source_sha256": self.source_sha256,
            "table_count": self.table_count,
            "ready": self.ready,
            "target_actions_authorized": self.target_actions_authorized,
            "blocking_issues": list(self.blocking_issues),
            "protected_cloud_tables": list(self.protected_cloud_tables),
            "tables": [asdict(item) for item in self.tables],
            "quarantine": asdict(self.quarantine),
        }


def _require_identifier(value: str, *, field: str) -> str:
    clean = str(value or "").strip()
    if clean and not _IDENT_RE.fullmatch(clean):
        raise ValueError(f"{field} must be a plain SQL identifier: {clean!r}")
    return clean


def _quoted_identifier(value: str) -> str:
    _require_identifier(value, field="table/column")
    return '"' + value.replace('"', '""') + '"'


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def load_table_policy(path: Path) -> dict[str, TablePolicy]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("schema_version") != POLICY_SCHEMA_VERSION:
        raise ValueError(f"cutover policy schema_version must be {POLICY_SCHEMA_VERSION}")
    raw_tables = payload.get("tables")
    if not isinstance(raw_tables, dict):
        raise ValueError("cutover policy tables must be an object")

    policies: dict[str, TablePolicy] = {}
    for raw_name, raw_policy in raw_tables.items():
        table_name = _require_identifier(str(raw_name), field="table name")
        if not table_name or not isinstance(raw_policy, dict):
            raise ValueError("each cutover policy table must be an object")
        disposition = str(raw_policy.get("disposition") or "").strip()
        if disposition not in ALLOWED_DISPOSITIONS:
            raise ValueError(f"unsupported disposition for {table_name}: {disposition!r}")
        target_table = _require_identifier(
            str(raw_policy.get("target_table") or ""), field="target_table"
        )
        cloud_absent_action = str(raw_policy.get("cloud_absent_action") or "preserve").strip()
        if cloud_absent_action not in ALLOWED_CLOUD_ABSENT_ACTIONS:
            raise ValueError(
                f"unsupported cloud_absent_action for {table_name}: {cloud_absent_action!r}"
            )
        timestamp_column = _require_identifier(
            str(raw_policy.get("timestamp_column") or ""), field="timestamp_column"
        )
        pending_predicate = str(raw_policy.get("pending_predicate") or "").strip()
        if pending_predicate and pending_predicate not in ALLOWED_PENDING_PREDICATES:
            raise ValueError(f"unsupported pending_predicate for {table_name}")
        row_predicate = str(raw_policy.get("row_predicate") or "").strip()
        if row_predicate and row_predicate not in ALLOWED_ROW_PREDICATES:
            raise ValueError(f"unsupported row_predicate for {table_name}")
        if disposition in DURABLE_DISPOSITIONS and not target_table:
            raise ValueError(f"{table_name} durable disposition requires target_table")
        if disposition == "history_180d" and not timestamp_column:
            raise ValueError(f"{table_name} history_180d requires timestamp_column")
        if disposition == "sync_control_exclude" and not pending_predicate:
            raise ValueError(f"{table_name} sync_control_exclude requires pending_predicate")
        if cloud_absent_action == "tombstone" and target_table in PROTECTED_CLOUD_TABLES:
            raise ValueError(f"protected cloud platform table cannot be tombstoned: {target_table}")
        if disposition in EXCLUDED_DISPOSITIONS and cloud_absent_action != "preserve":
            raise ValueError(f"excluded table {table_name} must preserve cloud rows")
        policies[table_name] = TablePolicy(
            disposition=disposition,
            target_table=target_table,
            cloud_absent_action=cloud_absent_action,
            timestamp_column=timestamp_column,
            pending_predicate=pending_predicate,
            row_predicate=row_predicate,
            rebuild_job=str(raw_policy.get("rebuild_job") or "").strip(),
            reason=str(raw_policy.get("reason") or "").strip(),
        )
    return policies


def _json_safe(value: Any) -> Any:
    if isinstance(value, bytes):
        return {"__bytes_hex__": value.hex()}
    return value


def _selected_rows_and_hash(
    connection: sqlite3.Connection,
    *,
    table_name: str,
    policy: TablePolicy,
    history_cutoff: datetime,
) -> tuple[int, str]:
    if policy.disposition not in DURABLE_DISPOSITIONS:
        return 0, ""
    columns = [
        str(row[1])
        for row in connection.execute(f"PRAGMA table_info({_quoted_identifier(table_name)})")
    ]
    if not columns:
        return 0, hashlib.sha256(b"").hexdigest()
    selected = ", ".join(_quoted_identifier(column) for column in columns)
    order_by = ", ".join(_quoted_identifier(column) for column in columns)
    sql = f"SELECT {selected} FROM {_quoted_identifier(table_name)}"
    if policy.row_predicate:
        sql += f" WHERE {policy.row_predicate}"
    sql += f" ORDER BY {order_by}"

    digest = hashlib.sha256()
    count = 0
    cursor = connection.execute(sql)
    timestamp_index = (
        columns.index(policy.timestamp_column) if policy.disposition == "history_180d" else -1
    )
    while rows := cursor.fetchmany(500):
        for row in rows:
            if timestamp_index >= 0 and _coerce_datetime(row[timestamp_index]) < history_cutoff:
                continue
            payload = {column: _json_safe(row[index]) for index, column in enumerate(columns)}
            digest.update(
                (json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
            )
            count += 1
    return count, digest.hexdigest()


def _coerce_datetime(value: Any) -> datetime:
    if isinstance(value, (int, float)):
        numeric = float(value)
        if abs(numeric) >= 10**12:
            numeric /= 1000
        return datetime.fromtimestamp(numeric, tz=UTC)
    clean = str(value or "").strip()
    if not clean:
        raise ValueError("history row has an empty timestamp")
    try:
        numeric = float(clean)
    except ValueError:
        normalized = clean[:-1] + "+00:00" if clean.endswith("Z") else clean
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError as exc:
            raise ValueError(f"history row has an invalid timestamp: {clean!r}") from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    if abs(numeric) >= 10**12:
        numeric /= 1000
    return datetime.fromtimestamp(numeric, tz=UTC)


def build_cutover_plan(
    database_path: Path,
    *,
    expected_sha256: str,
    policy: dict[str, TablePolicy],
    now: datetime | None = None,
) -> FullCloudCutoverPlan:
    source = database_path.resolve()
    if not source.is_file():
        raise ValueError(f"source SQLite does not exist: {source}")
    clean_expected = str(expected_sha256 or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", clean_expected):
        raise ValueError("expected_sha256 must be a 64-character lowercase hex digest")
    actual_sha256 = file_sha256(source)
    if actual_sha256 != clean_expected:
        raise ValueError(
            f"source SQLite SHA-256 mismatch: expected {clean_expected}, got {actual_sha256}"
        )
    wal_path = Path(str(source) + "-wal")
    if wal_path.exists() and wal_path.stat().st_size > 0:
        raise ValueError(
            "source SQLite has a non-empty WAL; freeze the old client and checkpoint before inventory"
        )

    generated = (now or datetime.now(UTC)).astimezone(UTC)
    cutoff = generated - timedelta(days=HISTORY_RETENTION_DAYS)
    uri = f"file:{source.as_posix()}?mode=ro&immutable=1"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    tables: list[CutoverTablePlan] = []
    blocking: list[str] = []
    nonempty_targets: dict[str, list[str]] = {}
    try:
        table_names = [
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        for table_name in table_names:
            table_policy = policy.get(table_name)
            source_rows = int(
                connection.execute(
                    f"SELECT COUNT(*) FROM {_quoted_identifier(table_name)}"
                ).fetchone()[0]
            )
            if table_policy is None:
                blocking.append(f"unclassified local table: {table_name}")
                tables.append(
                    CutoverTablePlan(
                        table_name=table_name,
                        disposition="unclassified",
                        target_table="",
                        source_rows=source_rows,
                        selected_rows=0,
                        selected_content_hash="",
                        cloud_absent_action="preserve",
                        unresolved_control_rows=0,
                        upload=False,
                        runtime_read_after_cutover=False,
                        rebuild_job="",
                        reason="Explicit operator-approved classification is required.",
                    )
                )
                continue

            unresolved = 0
            if table_policy.pending_predicate:
                unresolved = int(
                    connection.execute(
                        f"SELECT COUNT(*) FROM {_quoted_identifier(table_name)} "
                        f"WHERE {table_policy.pending_predicate}"
                    ).fetchone()[0]
                )
                if unresolved:
                    blocking.append(f"{table_name} has {unresolved} unresolved control rows")
            selected_rows, content_hash = _selected_rows_and_hash(
                connection,
                table_name=table_name,
                policy=table_policy,
                history_cutoff=cutoff,
            )
            if selected_rows and table_policy.target_table:
                nonempty_targets.setdefault(table_policy.target_table, []).append(table_name)
            tables.append(
                CutoverTablePlan(
                    table_name=table_name,
                    disposition=table_policy.disposition,
                    target_table=table_policy.target_table,
                    source_rows=source_rows,
                    selected_rows=selected_rows,
                    selected_content_hash=content_hash,
                    cloud_absent_action=table_policy.cloud_absent_action,
                    unresolved_control_rows=unresolved,
                    upload=table_policy.disposition in DURABLE_DISPOSITIONS,
                    runtime_read_after_cutover=False,
                    rebuild_job=table_policy.rebuild_job,
                    reason=table_policy.reason,
                )
            )
    finally:
        connection.close()

    for target_table, source_tables in sorted(nonempty_targets.items()):
        if len(source_tables) > 1:
            blocking.append(
                f"multiple non-empty local tables target {target_table}: "
                + ", ".join(sorted(source_tables))
            )

    ready = not blocking
    quarantine = QuarantinePlan(
        source_path=str(source),
        source_sha256=actual_sha256,
        runtime_read_allowed=False,
        retention_days=QUARANTINE_RETENTION_DAYS,
        quarantine_after_parity=True,
        delete_only_after_parity=True,
        purge_after=(generated + timedelta(days=QUARANTINE_RETENTION_DAYS)).isoformat(),
    )
    return FullCloudCutoverPlan(
        generated_at=generated.isoformat(),
        source_path=str(source),
        source_sha256=actual_sha256,
        table_count=len(tables),
        ready=ready,
        target_actions_authorized=ready,
        blocking_issues=tuple(blocking),
        protected_cloud_tables=PROTECTED_CLOUD_TABLES,
        tables=tuple(tables),
        quarantine=quarantine,
    )
