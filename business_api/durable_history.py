"""Delta-only durable-history reconciliation contract for the cloud cutover."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

RETIRED_LOCAL_TABLES = frozenset({"cache", "sync_queue", "sync_runtime", "sync_state", "schema_meta", "conflict_log"})
MERGED_AUTHORITY_TABLES = {"cloud_profiles": "business_users", "cloud_user_roles": "business_user_roles", "data_source_meta": "business_source_metadata"}
DURABLE_TARGETS = {
    "audit_log": "business_audit_history",
    "adjustments": "business_adjustment_history",
    "adjustment_log": "business_adjustment_history",
    "necessary_conflict_history": "business_conflict_history",
    **MERGED_AUTHORITY_TABLES,
}
CANONICAL_VIEWS = (
    "source", "project_master", "project_profile", "vendor_master", "cost_code", "flow", "cell", "cost_summary", "budget", "contract", "worker", "off_process", "report", "permissions",
)


@dataclass(frozen=True)
class Reconciliation:
    target: str
    source_count: int
    target_count: int
    source_hash: str
    target_hash: str
    missing: tuple[dict[str, Any], ...]
    unexplained: int


@dataclass(frozen=True)
class HistorySpec:
    source_name: str
    target_name: str
    key_fields: tuple[str, ...]
    reference_fields: tuple[str, ...] = ()
    amount_field: str = ""
    required_classification: str = ""

    def with_source(self, source_name: str) -> HistorySpec:
        return replace(self, source_name=source_name)


@dataclass(frozen=True)
class HistoryRecord:
    source_name: str
    target_name: str
    source_key: str
    payload: dict[str, Any]
    reference_key: str
    key_amount: Decimal


@dataclass(frozen=True)
class HistoryMetrics:
    count: int
    content_hash: str
    reference_count: int
    key_amount: str


@dataclass(frozen=True)
class ArchiveManifest:
    source_name: str
    archive_only: bool
    count: int
    source_hash: str
    time_min: str
    time_max: str


@dataclass(frozen=True)
class DeltaManifest:
    manifest_key: str
    source_name: str
    target_name: str
    archive_only: bool
    source_count: int
    target_count: int
    source_hash: str
    target_hash: str
    reference_count: int
    key_amount: str
    time_min: str = ""
    time_max: str = ""


@dataclass(frozen=True)
class DeltaTableResult:
    source_name: str
    target_name: str
    source_metrics: HistoryMetrics
    target_metrics: HistoryMetrics
    missing_count: int
    applied_count: int


@dataclass(frozen=True)
class DeltaRunResult:
    tables: tuple[DeltaTableResult, ...]
    archive: ArchiveManifest
    applied_rows: int
    manifest_writes: int
    total_writes: int


class DurableSourceAdapter(Protocol):
    def extract_durable_rows(self, source_name: str) -> list[dict[str, Any]]: ...

    def extract_archive_rows(self, source_name: str) -> list[dict[str, Any]]: ...


class DurableTargetAdapter(Protocol):
    def begin(self) -> None: ...

    def fetch_records(
        self,
        spec: HistorySpec,
        source_keys: tuple[str, ...],
    ) -> tuple[HistoryRecord, ...]: ...

    def insert_missing(
        self,
        spec: HistorySpec,
        records: tuple[HistoryRecord, ...],
    ) -> int: ...

    def upsert_manifest(self, manifest: DeltaManifest) -> int: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...


class SQLiteDurableSourceAdapter:
    def __init__(
        self,
        connection: Any,
        *,
        necessary_conflicts: list[dict[str, Any]] | None = None,
    ) -> None:
        self._connection = connection
        self._necessary_conflicts = [dict(row) for row in (necessary_conflicts or [])]

    def extract_durable_rows(self, source_name: str) -> list[dict[str, Any]]:
        if source_name in RETIRED_LOCAL_TABLES:
            raise ValueError(f"retired runtime table must not be migrated: {source_name}")
        if source_name == "necessary_conflict_history":
            return [dict(row) for row in self._necessary_conflicts]
        if source_name not in {"audit_log", "adjustment_log"}:
            raise ValueError(f"unapproved durable history source: {source_name}")
        return self._select_rows(source_name)

    def extract_archive_rows(self, source_name: str) -> list[dict[str, Any]]:
        if source_name != "conflict_log":
            raise ValueError(f"unapproved archive-only history source: {source_name}")
        return self._select_rows(source_name)

    def _select_rows(self, table_name: str) -> list[dict[str, Any]]:
        cursor = self._connection.execute(f'SELECT * FROM "{table_name}" ORDER BY id')
        columns = tuple(str(item[0]) for item in (cursor.description or ()))
        rows: list[dict[str, Any]] = []
        for row in cursor.fetchall():
            if hasattr(row, "keys"):
                rows.append({str(key): row[key] for key in row.keys()})
            else:
                rows.append(dict(zip(columns, row, strict=True)))
        return rows


class PostgresDurableTargetAdapter:
    def __init__(self, connection: Any) -> None:
        self._connection = connection

    def begin(self) -> None:
        return None

    def fetch_records(
        self,
        spec: HistorySpec,
        source_keys: tuple[str, ...],
    ) -> tuple[HistoryRecord, ...]:
        table_name = _approved_target_table(spec.target_name)
        if not source_keys:
            return ()
        sql = (
            f"select source_name, source_key, payload, reference_key, key_amount "
            f"from public.{table_name} where source_key = any(%s) order by source_key"
        )
        with self._connection.cursor() as cursor:
            cursor.execute(sql, (list(source_keys),))
            rows = cursor.fetchall()
        records: list[HistoryRecord] = []
        for row in rows:
            if not hasattr(row, "keys"):
                raise TypeError("Postgres durable target cursor must return mapping rows")
            payload = row["payload"]
            if isinstance(payload, str):
                payload = json.loads(payload)
            records.append(
                HistoryRecord(
                    source_name=str(row["source_name"]),
                    target_name=spec.target_name,
                    source_key=str(row["source_key"]),
                    payload=dict(payload or {}),
                    reference_key=str(row["reference_key"] or ""),
                    key_amount=_decimal_amount(row["key_amount"]),
                )
            )
        return tuple(records)

    def insert_missing(
        self,
        spec: HistorySpec,
        records: tuple[HistoryRecord, ...],
    ) -> int:
        if not records:
            return 0
        table_name = _approved_target_table(spec.target_name)
        sql = (
            f"insert into public.{table_name} "
            f"(source_name, source_key, payload, reference_key, key_amount) "
            f"values (%s, %s, %s::jsonb, %s, %s) "
            f"on conflict (source_key) do nothing"
        )
        params = [
            (
                record.source_name,
                record.source_key,
                json.dumps(record.payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                record.reference_key,
                record.key_amount,
            )
            for record in records
        ]
        with self._connection.cursor() as cursor:
            cursor.executemany(sql, params)
            return max(0, int(cursor.rowcount or 0))

    def upsert_manifest(self, manifest: DeltaManifest) -> int:
        sql = """
            insert into public.business_history_delta_manifest(
                target_name, source_name, durable_target_name, archive_only,
                source_count, target_count, source_hash, target_hash,
                reference_count, key_amount, source_time_min, source_time_max,
                manifest_hash
            ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            on conflict(target_name) do update set
                source_name = excluded.source_name,
                durable_target_name = excluded.durable_target_name,
                archive_only = excluded.archive_only,
                source_count = excluded.source_count,
                target_count = excluded.target_count,
                source_hash = excluded.source_hash,
                target_hash = excluded.target_hash,
                reference_count = excluded.reference_count,
                key_amount = excluded.key_amount,
                source_time_min = excluded.source_time_min,
                source_time_max = excluded.source_time_max,
                manifest_hash = excluded.manifest_hash,
                verified_at = now()
            where (
                business_history_delta_manifest.source_name,
                business_history_delta_manifest.durable_target_name,
                business_history_delta_manifest.archive_only,
                business_history_delta_manifest.source_count,
                business_history_delta_manifest.target_count,
                business_history_delta_manifest.source_hash,
                business_history_delta_manifest.target_hash,
                business_history_delta_manifest.reference_count,
                business_history_delta_manifest.key_amount,
                business_history_delta_manifest.source_time_min,
                business_history_delta_manifest.source_time_max,
                business_history_delta_manifest.manifest_hash
            ) is distinct from (
                excluded.source_name, excluded.durable_target_name, excluded.archive_only,
                excluded.source_count, excluded.target_count, excluded.source_hash,
                excluded.target_hash, excluded.reference_count, excluded.key_amount,
                excluded.source_time_min, excluded.source_time_max, excluded.manifest_hash
            )
        """
        params = (
            manifest.manifest_key,
            manifest.source_name,
            manifest.target_name,
            manifest.archive_only,
            manifest.source_count,
            manifest.target_count,
            manifest.source_hash,
            manifest.target_hash,
            manifest.reference_count,
            Decimal(manifest.key_amount),
            manifest.time_min or None,
            manifest.time_max or None,
            delta_manifest_hash(manifest),
        )
        with self._connection.cursor() as cursor:
            cursor.execute(sql, params)
            return max(0, int(cursor.rowcount or 0))

    def commit(self) -> None:
        self._connection.commit()

    def rollback(self) -> None:
        self._connection.rollback()


DEFAULT_HISTORY_SPECS = {
    "audit_log": HistorySpec(
        "audit_log",
        "business_audit_history",
        ("id",),
        ("entity_type", "entity_key", "field_key"),
    ),
    "adjustment_log": HistorySpec(
        "adjustment_log",
        "business_adjustment_history",
        ("id",),
        ("record_id", "row_id", "column_key"),
        "new_value",
    ),
    "necessary_conflict_history": HistorySpec(
        "necessary_conflict_history",
        "business_conflict_history",
        ("id",),
        ("entity_type", "entity_key", "field_key"),
        required_classification="necessary_business_conflict",
    ),
}


def canonical_hash(rows: list[dict[str, Any]], *, key_fields: tuple[str, ...]) -> str:
    normalized = [{key: row.get(key) for key in sorted(row)} for row in rows]
    normalized.sort(key=lambda row: tuple(str(row.get(key) or "") for key in key_fields))
    payload = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def classify_history(spec: HistorySpec, rows: list[dict[str, Any]]) -> tuple[HistoryRecord, ...]:
    if spec.source_name in RETIRED_LOCAL_TABLES:
        raise ValueError(f"retired runtime table must not be migrated: {spec.source_name}")
    if spec.target_name not in {
        "business_audit_history",
        "business_adjustment_history",
        "business_conflict_history",
    }:
        raise ValueError(f"unapproved durable history target: {spec.target_name}")
    records: list[HistoryRecord] = []
    for row in rows:
        if spec.required_classification and row.get("durable_classification") != spec.required_classification:
            raise ValueError(
                f"{spec.source_name} requires durable_classification={spec.required_classification}"
            )
        key_values = tuple(row.get(field) for field in spec.key_fields)
        if any(value is None or str(value) == "" for value in key_values):
            raise ValueError(f"{spec.source_name} row is missing durable key fields")
        key_payload = json.dumps(key_values, ensure_ascii=False, separators=(",", ":"))
        source_key = hashlib.sha256(key_payload.encode("utf-8")).hexdigest()
        reference_key = "|".join(
            str(row.get(field)) for field in spec.reference_fields if row.get(field) not in (None, "")
        )
        records.append(
            HistoryRecord(
                source_name=spec.source_name,
                target_name=spec.target_name,
                source_key=source_key,
                payload=dict(row),
                reference_key=reference_key,
                key_amount=_decimal_amount(row.get(spec.amount_field)) if spec.amount_field else Decimal(0),
            )
        )
    return tuple(records)


def history_metrics(records: tuple[HistoryRecord, ...]) -> HistoryMetrics:
    rows = [
        {"source_key": record.source_key, "payload": record.payload}
        for record in records
    ]
    total = sum((record.key_amount for record in records), Decimal(0))
    return HistoryMetrics(
        count=len(records),
        content_hash=canonical_hash(rows, key_fields=("source_key",)),
        reference_count=sum(1 for record in records if record.reference_key),
        key_amount=_decimal_text(total),
    )


def archive_manifest(source_name: str, rows: list[dict[str, Any]]) -> ArchiveManifest:
    if source_name != "conflict_log":
        raise ValueError(f"archive-only durable manifest is not approved for: {source_name}")
    times = [row.get("created_at") for row in rows if row.get("created_at") not in (None, "")]
    ordered_times = sorted(times, key=_time_sort_key)
    return ArchiveManifest(
        source_name=source_name,
        archive_only=True,
        count=len(rows),
        source_hash=canonical_hash(rows, key_fields=("id",)),
        time_min=str(ordered_times[0]) if ordered_times else "",
        time_max=str(ordered_times[-1]) if ordered_times else "",
    )


def run_durable_delta(
    source: DurableSourceAdapter,
    target: DurableTargetAdapter,
    *,
    specs: tuple[HistorySpec, ...] | None = None,
) -> DeltaRunResult:
    selected_specs = specs or tuple(DEFAULT_HISTORY_SPECS.values())
    legacy_archive = archive_manifest(
        "conflict_log",
        source.extract_archive_rows("conflict_log"),
    )
    target.begin()
    try:
        table_results: list[DeltaTableResult] = []
        applied_rows = 0
        for spec in selected_specs:
            source_records = classify_history(
                spec,
                source.extract_durable_rows(spec.source_name),
            )
            source_keys = tuple(record.source_key for record in source_records)
            existing = target.fetch_records(spec, source_keys)
            existing_by_key = {record.source_key: record for record in existing}
            if len(existing_by_key) != len(existing):
                raise RuntimeError(f"duplicate durable target keys: {spec.target_name}")
            source_by_key = {record.source_key: record for record in source_records}
            for source_key, existing_record in existing_by_key.items():
                if existing_record != source_by_key.get(source_key):
                    raise RuntimeError(
                        f"parity-approved target row differs and will not be overwritten: "
                        f"{spec.target_name}"
                    )
            missing = tuple(
                record for record in source_records if record.source_key not in existing_by_key
            )
            applied_count = target.insert_missing(spec, missing) if missing else 0
            applied_rows += applied_count
            verified_records = target.fetch_records(spec, source_keys)
            source_metrics = history_metrics(source_records)
            target_metrics = history_metrics(verified_records)
            if source_metrics != target_metrics:
                raise RuntimeError(f"durable delta verification failed: {spec.target_name}")
            table_results.append(
                DeltaTableResult(
                    source_name=spec.source_name,
                    target_name=spec.target_name,
                    source_metrics=source_metrics,
                    target_metrics=target_metrics,
                    missing_count=len(missing),
                    applied_count=applied_count,
                )
            )

        manifests = [_table_manifest(item) for item in table_results]
        manifests.append(_archive_delta_manifest(legacy_archive))
        manifest_writes = sum(target.upsert_manifest(item) for item in manifests)
        target.commit()
        return DeltaRunResult(
            tables=tuple(table_results),
            archive=legacy_archive,
            applied_rows=applied_rows,
            manifest_writes=manifest_writes,
            total_writes=applied_rows + manifest_writes,
        )
    except Exception:
        target.rollback()
        raise


def _table_manifest(result: DeltaTableResult) -> DeltaManifest:
    return DeltaManifest(
        manifest_key=result.target_name,
        source_name=result.source_name,
        target_name=result.target_name,
        archive_only=False,
        source_count=result.source_metrics.count,
        target_count=result.target_metrics.count,
        source_hash=result.source_metrics.content_hash,
        target_hash=result.target_metrics.content_hash,
        reference_count=result.source_metrics.reference_count,
        key_amount=result.source_metrics.key_amount,
    )


def _archive_delta_manifest(archive: ArchiveManifest) -> DeltaManifest:
    empty_hash = canonical_hash([], key_fields=("id",))
    return DeltaManifest(
        manifest_key=f"archive:{archive.source_name}",
        source_name=archive.source_name,
        target_name="",
        archive_only=True,
        source_count=archive.count,
        target_count=0,
        source_hash=archive.source_hash,
        target_hash=empty_hash,
        reference_count=0,
        key_amount="0",
        time_min=archive.time_min,
        time_max=archive.time_max,
    )


def delta_manifest_hash(manifest: DeltaManifest) -> str:
    payload = {
        "manifest_key": manifest.manifest_key,
        "source_name": manifest.source_name,
        "target_name": manifest.target_name,
        "archive_only": manifest.archive_only,
        "source_count": manifest.source_count,
        "target_count": manifest.target_count,
        "source_hash": manifest.source_hash,
        "target_hash": manifest.target_hash,
        "reference_count": manifest.reference_count,
        "key_amount": manifest.key_amount,
        "time_min": manifest.time_min,
        "time_max": manifest.time_max,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _approved_target_table(target_name: str) -> str:
    if target_name not in {
        "business_audit_history",
        "business_adjustment_history",
        "business_conflict_history",
    }:
        raise ValueError(f"unapproved durable history target: {target_name}")
    return target_name


def _decimal_amount(value: Any) -> Decimal:
    if value in (None, ""):
        return Decimal(0)
    try:
        parsed = Decimal(str(value).replace(",", ""))
    except (InvalidOperation, ValueError):
        return Decimal(0)
    return parsed if parsed.is_finite() else Decimal(0)


def _decimal_text(value: Decimal) -> str:
    return format(value.normalize(), "f") if value else "0"


def _time_sort_key(value: Any) -> tuple[int, Decimal | str]:
    try:
        return (0, Decimal(str(value)))
    except InvalidOperation:
        return (1, str(value))


def reconcile_delta(source: list[dict[str, Any]], target: list[dict[str, Any]], *, target_name: str, key_fields: tuple[str, ...], amount_field: str = "") -> Reconciliation:
    if target_name in RETIRED_LOCAL_TABLES:
        raise ValueError(f"retired runtime table must not be migrated: {target_name}")
    target_keys = {tuple(row.get(key) for key in key_fields) for row in target}
    missing = tuple(row for row in source if tuple(row.get(key) for key in key_fields) not in target_keys)
    source_hash = canonical_hash(source, key_fields=key_fields)
    target_hash = canonical_hash(target, key_fields=key_fields)
    unexplained = 0 if not missing else len(missing)
    if amount_field:
        source_amount = sum(float(row.get(amount_field) or 0) for row in source)
        target_amount = sum(float(row.get(amount_field) or 0) for row in target)
        if target_amount > source_amount:
            unexplained += 1
    return Reconciliation(target_name, len(source), len(target), source_hash, target_hash, missing, unexplained)


def fourteen_view_hashes(rows_by_view: dict[str, list[dict[str, Any]]], *, key_fields: dict[str, tuple[str, ...]]) -> dict[str, str]:
    return {view: canonical_hash(rows_by_view.get(view, []), key_fields=key_fields.get(view, ("id",))) for view in CANONICAL_VIEWS}
