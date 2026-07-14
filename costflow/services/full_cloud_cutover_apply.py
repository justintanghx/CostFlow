"""Fail-closed planning and parity checks for the 2.2.2 authority cutover.

The bundle capture module owns immutable SQLite evidence.  This module owns the
target-side contract: every source column must have a deliberate destination,
every target primary key must be populated, and an authoritative-set table may
only be applied when reversible tombstones are supported.  PostgreSQL I/O is
injected through :class:`CutoverTargetAdapter` so dry-run and unit tests never
need credentials or a network connection.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from costflow.services.full_cloud_cutover import (
    PROTECTED_CLOUD_TABLES,
    TablePolicy,
    cutover_policy_sha256,
    file_sha256,
    verify_cutover_bundle,
)

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_HISTORY_SOURCES = frozenset({"audit_log", "adjustment_log"})
_TOMBSTONE_COLUMNS = frozenset({"is_deleted", "deleted_at", "revision"})
_REBUILDABLE_SOURCE_COLUMNS = {
    "flow_transactions": frozenset(
        {
            "recognized_project_id",
            "recognized_project_name",
            "recognized_project_state",
            "recognized_project_method",
            "recognized_project_score",
            "recognized_vendor_id",
            "recognized_vendor_name",
            "recognized_vendor_state",
            "recognized_vendor_method",
            "recognized_vendor_score",
        }
    )
}


@dataclass(frozen=True)
class TargetTableSchema:
    table_name: str
    columns: tuple[str, ...]
    primary_key: tuple[str, ...]
    required_insert_columns: tuple[str, ...] = ()


@dataclass(frozen=True)
class CutoverApplyTablePlan:
    source_table: str
    target_table: str
    file_name: str
    file_sha256: str
    source_columns: tuple[str, ...]
    target_columns: tuple[str, ...]
    primary_key: tuple[str, ...]
    selected_rows: int
    cloud_absent_action: str
    transform: str
    constant_columns: tuple[tuple[str, Any], ...]
    status: str
    issues: tuple[str, ...]


@dataclass(frozen=True)
class CutoverApplyPlan:
    manifest_path: str
    manifest_sha256: str
    source_sha256: str
    policy_sha256: str
    authoritative_org_id: str
    ready: bool
    issues: tuple[str, ...]
    tables: tuple[CutoverApplyTablePlan, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "manifest_path": self.manifest_path,
            "manifest_sha256": self.manifest_sha256,
            "source_sha256": self.source_sha256,
            "policy_sha256": self.policy_sha256,
            "authoritative_org_id": self.authoritative_org_id,
            "ready": self.ready,
            "issues": list(self.issues),
            "tables": [asdict(table) for table in self.tables],
        }


@dataclass(frozen=True)
class CutoverTargetTableResult:
    source_table: str
    target_table: str
    upserted_rows: int
    tombstoned_rows: int
    active_scope_rows: int
    verified_content_hash: str


@dataclass(frozen=True)
class CutoverApplyResult:
    cutover_run_id: str
    manifest_sha256: str
    committed: bool
    tables: tuple[CutoverTargetTableResult, ...]


class CutoverTargetAdapter(Protocol):
    """Transactional target seam; implementations must journal before images."""

    def begin(
        self,
        *,
        cutover_run_id: str,
        manifest_sha256: str,
        source_sha256: str,
        operator_identity: str,
    ) -> None: ...

    def apply_table(
        self,
        *,
        cutover_run_id: str,
        table: CutoverApplyTablePlan,
        rows: Iterable[dict[str, Any]],
    ) -> CutoverTargetTableResult: ...

    def finish(self, *, cutover_run_id: str) -> None: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...


def _clean_identifier(value: str, *, field: str) -> str:
    clean = str(value or "").strip()
    if not _IDENT_RE.fullmatch(clean):
        raise ValueError(f"{field} must be a plain SQL identifier: {clean!r}")
    return clean


def _history_target_columns(source_table: str) -> tuple[str, ...]:
    if source_table == "audit_log":
        return ("source_name", "source_key", "payload", "reference_key", "key_amount")
    if source_table == "adjustment_log":
        return ("source_name", "source_key", "payload", "reference_key", "key_amount")
    raise ValueError(f"unsupported durable history source: {source_table}")


def _constant_columns(
    *,
    source_columns: tuple[str, ...],
    target_columns: tuple[str, ...],
    authoritative_org_id: str,
    cloud_absent_action: str,
) -> tuple[tuple[str, Any], ...]:
    constants: list[tuple[str, Any]] = []
    if "org_id" in target_columns and "org_id" not in source_columns:
        constants.append(("org_id", authoritative_org_id))
    if cloud_absent_action == "tombstone":
        if "is_deleted" in target_columns and "is_deleted" not in source_columns:
            constants.append(("is_deleted", 0))
        if "deleted_at" in target_columns and "deleted_at" not in source_columns:
            constants.append(("deleted_at", None))
    return tuple(constants)


def build_cutover_apply_plan(
    manifest_path: Path,
    *,
    expected_source_sha256: str,
    expected_policy: dict[str, TablePolicy],
    target_schemas: dict[str, TargetTableSchema],
    authoritative_org_id: str,
) -> CutoverApplyPlan:
    """Bind a verified bundle to exact target columns and primary keys."""

    clean_org_id = str(authoritative_org_id or "").strip()
    if not clean_org_id:
        raise ValueError("authoritative_org_id is required")
    expected_policy_sha256 = cutover_policy_sha256(expected_policy)
    verification = verify_cutover_bundle(
        manifest_path,
        expected_source_sha256=expected_source_sha256,
        expected_policy_sha256=expected_policy_sha256,
        expected_policy=expected_policy,
    )
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    issues = list(verification.issues)
    table_plans: list[CutoverApplyTablePlan] = []
    seen_targets: set[str] = set()
    for raw_entry in payload.get("tables") or []:
        if not isinstance(raw_entry, dict) or raw_entry.get("upload") is not True:
            continue
        source_table = _clean_identifier(
            str(raw_entry.get("source_table") or ""), field="source table"
        )
        target_table = _clean_identifier(
            str(raw_entry.get("target_table") or ""), field="target table"
        )
        source_columns = tuple(str(item) for item in raw_entry.get("source_columns") or ())
        table_issues: list[str] = []
        schema = target_schemas.get(target_table)
        if target_table in seen_targets:
            table_issues.append("multiple source tables target the same authority table")
        seen_targets.add(target_table)
        if target_table in PROTECTED_CLOUD_TABLES:
            table_issues.append("protected platform table cannot be a cutover target")
        if schema is None:
            target_columns: tuple[str, ...] = ()
            primary_key: tuple[str, ...] = ()
            table_issues.append("target schema is unavailable")
        else:
            if schema.table_name != target_table:
                table_issues.append("target schema name mismatch")
            target_columns = tuple(schema.columns)
            primary_key = tuple(schema.primary_key)
            if not primary_key:
                table_issues.append("target table has no primary key")
        transform = "durable_history" if source_table in _HISTORY_SOURCES else "direct"
        cloud_absent_action = str(raw_entry.get("cloud_absent_action") or "").strip()
        constants = _constant_columns(
            source_columns=source_columns,
            target_columns=target_columns,
            authoritative_org_id=clean_org_id,
            cloud_absent_action=cloud_absent_action,
        )
        constant_names = {name for name, _value in constants}
        if transform == "durable_history":
            mapped_target_columns = _history_target_columns(source_table)
            missing_history_columns = set(mapped_target_columns) - set(target_columns)
            if missing_history_columns:
                table_issues.append(
                    "durable history target columns missing: "
                    + ", ".join(sorted(missing_history_columns))
                )
        else:
            mapped_target_columns = tuple(
                column for column in source_columns if column in set(target_columns)
            )
            skipped_source = (
                set(source_columns)
                - set(mapped_target_columns)
                - set(_REBUILDABLE_SOURCE_COLUMNS.get(source_table, ()))
            )
            if skipped_source:
                table_issues.append(
                    "source columns have no target mapping: " + ", ".join(sorted(skipped_source))
                )
        supplied_columns = set(mapped_target_columns) | constant_names
        missing_primary_key = set(primary_key) - supplied_columns
        if missing_primary_key:
            table_issues.append(
                "target primary key is not supplied: " + ", ".join(sorted(missing_primary_key))
            )
        if schema is not None:
            missing_required = set(schema.required_insert_columns) - supplied_columns
            if missing_required:
                table_issues.append(
                    "required target columns are not supplied: "
                    + ", ".join(sorted(missing_required))
                )
        if cloud_absent_action == "tombstone" and not _TOMBSTONE_COLUMNS.issubset(target_columns):
            table_issues.append("target does not support reversible tombstones")
        status = "blocked" if table_issues else "ready"
        table_plan = CutoverApplyTablePlan(
            source_table=source_table,
            target_table=target_table,
            file_name=str(raw_entry.get("file_name") or ""),
            file_sha256=str(raw_entry.get("sha256") or "").strip().lower(),
            source_columns=source_columns,
            target_columns=tuple(mapped_target_columns),
            primary_key=primary_key,
            selected_rows=int(raw_entry.get("selected_rows") or 0),
            cloud_absent_action=cloud_absent_action,
            transform=transform,
            constant_columns=constants,
            status=status,
            issues=tuple(table_issues),
        )
        table_plans.append(table_plan)
        issues.extend(f"{source_table}: {issue}" for issue in table_issues)
    return CutoverApplyPlan(
        manifest_path=str(manifest_path.resolve()),
        manifest_sha256=file_sha256(manifest_path),
        source_sha256=expected_source_sha256,
        policy_sha256=expected_policy_sha256,
        authoritative_org_id=clean_org_id,
        ready=not issues,
        issues=tuple(issues),
        tables=tuple(table_plans),
    )


def _source_key(row: dict[str, Any], fields: tuple[str, ...]) -> str:
    values = tuple(row.get(field) for field in fields)
    if any(value is None or str(value) == "" for value in values):
        raise ValueError("durable history row is missing its source key")
    encoded = json.dumps(values, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _history_reference(row: dict[str, Any], fields: tuple[str, ...]) -> str:
    return "|".join(str(row.get(field)) for field in fields if row.get(field) not in (None, ""))


def _history_amount(value: Any) -> str:
    try:
        return format(Decimal(str(value or 0)), "f")
    except InvalidOperation as exc:
        raise ValueError(f"invalid adjustment amount: {value!r}") from exc


def _source_transaction_json(value: Any) -> Any:
    """Match SQLite JSON text to the PostgreSQL jsonb round-trip type."""

    if value is None or isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str):
        raise ValueError("flow_transactions raw_json must be JSON text")
    try:
        payload = json.loads(value)
    except json.JSONDecodeError as exc:
        raise ValueError("flow_transactions raw_json is invalid JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("flow_transactions raw_json must be a JSON object")
    return payload


def transform_cutover_row(
    table: CutoverApplyTablePlan,
    row: dict[str, Any],
    *,
    authoritative_org_id: str,
    source_org_id: str = "local",
) -> dict[str, Any]:
    """Produce the exact target row without silently dropping source fields."""

    if set(row) != set(table.source_columns):
        raise ValueError(f"{table.source_table} row columns differ from the manifest")
    if table.transform == "durable_history":
        if table.source_table == "audit_log":
            result = {
                "source_name": "audit_log",
                "source_key": _source_key(row, ("id",)),
                "payload": dict(row),
                "reference_key": _history_reference(
                    row, ("entity_type", "entity_key", "field_key")
                ),
                "key_amount": "0",
            }
        elif table.source_table == "adjustment_log":
            result = {
                "source_name": "adjustment_log",
                "source_key": _source_key(row, ("id",)),
                "payload": dict(row),
                "reference_key": _history_reference(row, ("record_id", "row_id", "column_key")),
                "key_amount": _history_amount(row.get("new_value")),
            }
        else:
            raise ValueError(f"unsupported durable history source: {table.source_table}")
    else:
        result = {column: row.get(column) for column in table.target_columns}
        if table.source_table == "flow_transactions" and "raw_json" in result:
            result["raw_json"] = _source_transaction_json(result["raw_json"])
        if "org_id" in result:
            raw_org_id = str(result.get("org_id") or "").strip()
            if raw_org_id not in {source_org_id, authoritative_org_id}:
                raise ValueError(
                    f"{table.source_table} contains an unexpected organization identity"
                )
            result["org_id"] = authoritative_org_id
    result.update(dict(table.constant_columns))
    return result


def iter_transformed_rows(
    root: Path,
    table: CutoverApplyTablePlan,
    *,
    authoritative_org_id: str,
) -> Iterable[dict[str, Any]]:
    """Yield one verified table without loading the JSONL payload into memory."""

    table_file = root / table.file_name
    if file_sha256(table_file) != table.file_sha256:
        raise ValueError(f"{table.source_table} bundle file changed after planning")
    row_count = 0
    with table_file.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            clean = line.strip()
            if not clean:
                continue
            payload = json.loads(clean)
            if not isinstance(payload, dict):
                raise ValueError(f"{table.source_table}:{line_number} is not an object")
            yield transform_cutover_row(
                table,
                payload,
                authoritative_org_id=authoritative_org_id,
            )
            row_count += 1
    if row_count != table.selected_rows:
        raise ValueError(f"{table.source_table} row count differs from the manifest")


def canonical_target_rows_hash(
    rows: Iterable[dict[str, Any]],
    *,
    primary_key: tuple[str, ...],
    columns: tuple[str, ...],
) -> str:
    """Hash a row set independent of query order with bounded row payload memory."""

    row_digests: list[str] = []
    for row in rows:
        if any(row.get(key) in (None, "") for key in primary_key):
            raise ValueError("target parity row has an empty primary key")
        normalized = {
            column: _canonical_target_value(row.get(column), column=column)
            for column in columns
        }
        payload = json.dumps(
            normalized,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        row_digests.append(hashlib.sha256(payload.encode("utf-8")).hexdigest())
    row_digests.sort()
    return hashlib.sha256("\n".join(row_digests).encode("ascii")).hexdigest()


def _canonical_target_value(value: Any, *, column: str = "") -> Any:
    if value is None or isinstance(value, (str, bool)):
        if isinstance(value, str) and column.endswith("_at"):
            return _canonical_timestamp(value)
        return value
    if isinstance(value, (int, float, Decimal)):
        try:
            number = Decimal(str(value))
        except InvalidOperation as exc:
            raise ValueError(f"invalid numeric cutover value: {value!r}") from exc
        if not number.is_finite():
            raise ValueError(f"non-finite numeric cutover value: {value!r}")
        text = "0" if number == 0 else format(number.normalize(), "f")
        return {"$number": text}
    if isinstance(value, datetime):
        return _canonical_timestamp(value)
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, bytes):
        return {"$bytes": value.hex()}
    if isinstance(value, dict):
        return {
            str(key): _canonical_target_value(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_canonical_target_value(item) for item in value]
    raise TypeError(f"unsupported cutover parity value: {type(value).__name__}")


def _canonical_timestamp(value: str | datetime) -> str:
    parsed = value
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return value
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC)
    return parsed.isoformat(timespec="microseconds")


def active_cutover_rows_count(rows: Iterable[dict[str, Any]]) -> int:
    """Count source-authority rows that must remain active after cutover."""

    active = 0
    for row in rows:
        deleted = row.get("is_deleted", 0)
        if deleted in (None, "", 0, False, "0"):
            active += 1
        elif deleted not in (1, True, "1"):
            raise ValueError(f"invalid is_deleted value in cutover row: {deleted!r}")
    return active


def cutover_parity_columns(table: CutoverApplyTablePlan) -> tuple[str, ...]:
    """Return every source-bound target column, including injected identities."""

    columns = list(table.target_columns)
    for name, _value in table.constant_columns:
        if name not in columns:
            columns.append(name)
    return tuple(columns)


def apply_cutover_plan(
    plan: CutoverApplyPlan,
    target: CutoverTargetAdapter,
    *,
    cutover_run_id: str,
    operator_identity: str,
) -> CutoverApplyResult:
    """Apply one ready plan transactionally and verify target parity before commit."""

    if not plan.ready:
        raise ValueError("cutover apply plan is blocked: " + "; ".join(plan.issues))
    clean_run_id = str(cutover_run_id or "").strip()
    clean_operator = str(operator_identity or "").strip()
    if not clean_run_id or not clean_operator:
        raise ValueError("cutover_run_id and operator_identity are required")
    manifest_path = Path(plan.manifest_path)
    if file_sha256(manifest_path) != plan.manifest_sha256:
        raise ValueError("cutover manifest changed after planning")
    root = manifest_path.parent
    for table in plan.tables:
        if file_sha256(root / table.file_name) != table.file_sha256:
            raise ValueError(f"{table.source_table} bundle file changed after planning")
    target.begin(
        cutover_run_id=clean_run_id,
        manifest_sha256=plan.manifest_sha256,
        source_sha256=plan.source_sha256,
        operator_identity=clean_operator,
    )
    results: list[CutoverTargetTableResult] = []
    try:
        for table in plan.tables:
            result = target.apply_table(
                cutover_run_id=clean_run_id,
                table=table,
                rows=iter_transformed_rows(
                    root,
                    table,
                    authoritative_org_id=plan.authoritative_org_id,
                ),
            )
            expected_hash = canonical_target_rows_hash(
                iter_transformed_rows(
                    root,
                    table,
                    authoritative_org_id=plan.authoritative_org_id,
                ),
                primary_key=table.primary_key,
                columns=cutover_parity_columns(table),
            )
            if expected_hash != result.verified_content_hash:
                raise RuntimeError(f"cutover target parity failed: {table.target_table}")
            if (
                table.cloud_absent_action == "tombstone"
                and result.active_scope_rows
                != active_cutover_rows_count(
                    iter_transformed_rows(
                        root,
                        table,
                        authoritative_org_id=plan.authoritative_org_id,
                    )
                )
            ):
                raise RuntimeError(f"cutover active target count failed: {table.target_table}")
            results.append(result)
        target.finish(cutover_run_id=clean_run_id)
        target.commit()
    except Exception:
        target.rollback()
        raise
    return CutoverApplyResult(
        cutover_run_id=clean_run_id,
        manifest_sha256=plan.manifest_sha256,
        committed=True,
        tables=tuple(results),
    )
