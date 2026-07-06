"""Cloud-migration readiness diagnostics for the local SQLite cache."""

from __future__ import annotations

import json
import os
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from ..db import SCHEMA_VERSION, Database
from ..paths import diagnostics_dir
from ..schema import record_id_for_key

READINESS_CLASSES = {
    "cloud_authoritative_now",
    "future_cloud_authoritative",
    "local_cache_rebuildable",
    "local_runtime_private",
    "migration_required_user_data",
    "do_not_migrate",
}

BLOCKER_LEVELS = {"none", "low", "medium", "high", "critical"}

_PRIORITY_TABLES = (
    "flow_transactions",
    "split_rows",
    "cell_state",
    "cloud_project_master",
    "cloud_vendor_master",
    "cloud_project_profile",
    "cloud_project_mapping",
    "cloud_vendor_mapping",
    "cloud_source_rows",
    "cloud_source_version_records",
    "cloud_source_row_fingerprints",
    "cloud_source_import_versions",
    "cloud_project_budget_versions",
    "cloud_project_budget_tabs",
    "cloud_budget_rows",
    "cloud_contract_ledger",
    "cloud_contract_ledger_lines",
    "cloud_off_process_cost",
    "cloud_report_versions",
    "cloud_report_snapshots",
    "cloud_report_revision_versions",
    "cloud_custom_columns",
    "cloud_custom_cell_values",
    "cloud_rescue_requests",
    "sync_queue",
    "audit_log",
    "conflict_log",
    "settings",
    "translation_cache",
    "downloads_index",
    "split_cache_meta",
    "presenter_cache",
    "ocr_text_cache",
    "cost_code_embeddings",
)


@dataclass(frozen=True)
class OrphanCheck:
    name: str
    sql: str


@dataclass(frozen=True)
class TableSpec:
    classification: str
    recommended_cloud_target: str
    logical_key: tuple[str, ...] = ()
    pending_entity_types: tuple[str, ...] = ()
    conflict_entity_types: tuple[str, ...] = ()
    orphan_checks: tuple[OrphanCheck, ...] = ()
    rls_required: bool = False
    occ_required: bool = False
    audit_required: bool = False
    blocker_level: str = "none"
    notes: str = ""


@dataclass(frozen=True)
class TableReadiness:
    table_name: str
    classification: str
    row_count: int
    primary_key: tuple[str, ...]
    logical_key: tuple[str, ...]
    duplicate_key_count: int
    orphan_reference_count: int
    tombstone_count: int
    pending_sync_count: int
    unresolved_conflict_count: int
    content_hash_available: bool
    recommended_cloud_target: str
    rls_required: bool
    occ_required: bool
    audit_required: bool
    blocker_level: str
    notes: str = ""


@dataclass(frozen=True)
class CloudMigrationReadinessReport:
    generated_at: str
    database_path: str
    schema_version: int
    tables: tuple[TableReadiness, ...]
    summary: Mapping[str, object] = field(default_factory=dict)

    def table(self, name: str) -> TableReadiness | None:
        for item in self.tables:
            if item.table_name == name:
                return item
        return None

    def to_dict(self) -> dict[str, object]:
        return {
            "generated_at": self.generated_at,
            "database_path": self.database_path,
            "schema_version": self.schema_version,
            "summary": dict(self.summary),
            "tables": [asdict(item) for item in self.tables],
        }


_TABLE_SPECS: dict[str, TableSpec] = {
    "flow_transactions": TableSpec(
        classification="future_cloud_authoritative",
        recommended_cloud_target="source_transactions",
        logical_key=("record_key",),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="high",
        notes="Current local source cache; future cloud model must preserve raw source payload and recognition snapshots separately.",
    ),
    "split_rows": TableSpec(
        classification="migration_required_user_data",
        recommended_cloud_target="split_rows (manual rows authoritative, auto rows rebuildable)",
        logical_key=("row_id",),
        pending_entity_types=("split_row",),
        conflict_entity_types=("split_row",),
        orphan_checks=(
            OrphanCheck(
                "missing_source_record",
                """
                SELECT COUNT(*) FROM split_rows s
                WHERE COALESCE(s.is_deleted, 0)=0
                  AND COALESCE(s.record_key, '')!=''
                  AND COALESCE(s.record_key, '') NOT LIKE 'OFFPROC:%'
                  AND NOT EXISTS (
                    SELECT 1 FROM flow_transactions f
                    WHERE f.record_key=s.record_key
                  )
                """,
            ),
        ),
        rls_required=True,
        occ_required=False,
        audit_required=True,
        blocker_level="high",
        notes="Manual split rows must migrate; auto split rows can be rebuilt from cloud source and master revisions.",
    ),
    "cell_state": TableSpec(
        classification="migration_required_user_data",
        recommended_cloud_target="cell_state",
        logical_key=("record_id", "column"),
        pending_entity_types=("cell_state",),
        conflict_entity_types=("cell_state",),
        orphan_checks=(
            OrphanCheck(
                "missing_source_record_by_record_key_hash",
                "",
            ),
        ),
        rls_required=True,
        occ_required=False,
        audit_required=True,
        blocker_level="critical",
        notes="Contains user-edited cells and manual recognition overrides that cannot be recomputed safely.",
    ),
    "cloud_project_master": TableSpec(
        classification="cloud_authoritative_now",
        recommended_cloud_target="cloud_project_master",
        logical_key=("org_id", "project_id"),
        pending_entity_types=("project_master",),
        conflict_entity_types=("project_master",),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="medium",
        notes="project_id is a hidden technical UID; project_number is display-only.",
    ),
    "cloud_vendor_master": TableSpec(
        classification="cloud_authoritative_now",
        recommended_cloud_target="cloud_vendor_master",
        logical_key=("org_id", "vendor_id"),
        pending_entity_types=("vendor_master",),
        conflict_entity_types=("vendor_master",),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="medium",
        notes="vendor_id is a hidden technical UID; vendor_number is display-only.",
    ),
    "cloud_project_profile": TableSpec(
        classification="cloud_authoritative_now",
        recommended_cloud_target="cloud_project_profile",
        logical_key=("org_id", "project_id"),
        pending_entity_types=("project_profile",),
        conflict_entity_types=("project_profile",),
        orphan_checks=(
            OrphanCheck(
                "missing_project_master",
                """
                SELECT COUNT(*) FROM cloud_project_profile p
                WHERE COALESCE(p.is_deleted, 0)=0
                  AND NOT EXISTS (
                    SELECT 1 FROM cloud_project_master m
                    WHERE m.org_id=p.org_id
                      AND m.project_id=p.project_id
                      AND COALESCE(m.is_deleted, 0)=0
                  )
                """,
            ),
        ),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="high",
        notes="Profile rows depend on hidden project UID continuity through migration.",
    ),
    "cloud_project_mapping": TableSpec(
        classification="cloud_authoritative_now",
        recommended_cloud_target="cloud_project_mapping",
        logical_key=("org_id", "source_project_token"),
        orphan_checks=(
            OrphanCheck(
                "missing_project_master",
                """
                SELECT COUNT(*) FROM cloud_project_mapping p
                WHERE COALESCE(p.is_deleted, 0)=0
                  AND COALESCE(p.project_id, '')!=''
                  AND NOT EXISTS (
                    SELECT 1 FROM cloud_project_master m
                    WHERE m.org_id=p.org_id
                      AND m.project_id=p.project_id
                      AND COALESCE(m.is_deleted, 0)=0
                  )
                """,
            ),
        ),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="medium",
    ),
    "cloud_vendor_mapping": TableSpec(
        classification="cloud_authoritative_now",
        recommended_cloud_target="cloud_vendor_mapping",
        logical_key=("org_id", "raw_vendor_name"),
        orphan_checks=(
            OrphanCheck(
                "missing_vendor_master",
                """
                SELECT COUNT(*) FROM cloud_vendor_mapping v
                WHERE COALESCE(v.is_deleted, 0)=0
                  AND COALESCE(v.vendor_id, '')!=''
                  AND NOT EXISTS (
                    SELECT 1 FROM cloud_vendor_master m
                    WHERE m.org_id=v.org_id
                      AND m.vendor_id=v.vendor_id
                      AND COALESCE(m.is_deleted, 0)=0
                  )
                """,
            ),
        ),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="medium",
    ),
    "cloud_source_rows": TableSpec(
        classification="future_cloud_authoritative",
        recommended_cloud_target="source_rows",
        logical_key=("org_id", "source_key", "record_key"),
        pending_entity_types=("source_row",),
        conflict_entity_types=("source_row",),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="high",
        notes="Row-delta source staging already exists; future full-cloud source model should grow from here.",
    ),
    "cloud_source_version_records": TableSpec(
        classification="future_cloud_authoritative",
        recommended_cloud_target="source_artifacts",
        logical_key=("org_id", "source_key"),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="medium",
    ),
    "cloud_source_row_fingerprints": TableSpec(
        classification="future_cloud_authoritative",
        recommended_cloud_target="source_row_fingerprints",
        logical_key=("org_id", "source_key", "record_key"),
        rls_required=True,
        occ_required=True,
        audit_required=False,
        blocker_level="medium",
    ),
    "cloud_source_import_versions": TableSpec(
        classification="future_cloud_authoritative",
        recommended_cloud_target="source_import_batches",
        logical_key=("org_id", "source_key"),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="medium",
    ),
    "cloud_project_budget_versions": TableSpec(
        classification="cloud_authoritative_now",
        recommended_cloud_target="cloud_project_budget_versions",
        logical_key=("org_id", "project_id", "version_id"),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="high",
    ),
    "cloud_project_budget_tabs": TableSpec(
        classification="cloud_authoritative_now",
        recommended_cloud_target="cloud_project_budget_tabs",
        logical_key=("org_id", "project_id"),
        orphan_checks=(
            OrphanCheck(
                "missing_project_master",
                """
                SELECT COUNT(*) FROM cloud_project_budget_tabs t
                WHERE COALESCE(t.is_deleted, 0)=0
                  AND NOT EXISTS (
                    SELECT 1 FROM cloud_project_master m
                    WHERE m.org_id=t.org_id
                      AND m.project_id=t.project_id
                      AND COALESCE(m.is_deleted, 0)=0
                  )
                """,
            ),
        ),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="high",
    ),
    "cloud_budget_rows": TableSpec(
        classification="cloud_authoritative_now",
        recommended_cloud_target="cloud_budget_rows",
        logical_key=("org_id", "batch_id", "row_key"),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="high",
    ),
    "cloud_contract_ledger": TableSpec(
        classification="cloud_authoritative_now",
        recommended_cloud_target="cloud_contract_ledger",
        logical_key=("org_id", "id"),
        pending_entity_types=("contract_ledger",),
        conflict_entity_types=("contract_ledger",),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="high",
    ),
    "cloud_contract_ledger_lines": TableSpec(
        classification="cloud_authoritative_now",
        recommended_cloud_target="cloud_contract_ledger_lines",
        logical_key=("org_id", "id"),
        pending_entity_types=("contract_ledger_line",),
        conflict_entity_types=("contract_ledger_line",),
        orphan_checks=(
            OrphanCheck(
                "missing_contract_head",
                """
                SELECT COUNT(*) FROM cloud_contract_ledger_lines l
                WHERE COALESCE(l.is_deleted, 0)=0
                  AND NOT EXISTS (
                    SELECT 1 FROM cloud_contract_ledger h
                    WHERE h.org_id=l.org_id
                      AND h.id=l.contract_id
                      AND COALESCE(h.is_deleted, 0)=0
                  )
                """,
            ),
        ),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="high",
    ),
    "cloud_off_process_cost": TableSpec(
        classification="cloud_authoritative_now",
        recommended_cloud_target="cloud_off_process_cost",
        logical_key=("org_id", "id"),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="high",
    ),
    "cloud_custom_columns": TableSpec(
        classification="cloud_authoritative_now",
        recommended_cloud_target="cloud_custom_columns",
        logical_key=("org_id", "view_key", "column_key"),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="medium",
    ),
    "cloud_custom_cell_values": TableSpec(
        classification="cloud_authoritative_now",
        recommended_cloud_target="cloud_custom_cell_values",
        logical_key=("org_id", "row_id", "column_key"),
        pending_entity_types=("custom_cell_value",),
        conflict_entity_types=("custom_cell_value",),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="high",
    ),
    "cloud_report_versions": TableSpec(
        classification="cloud_authoritative_now",
        recommended_cloud_target="cloud_report_versions",
        logical_key=("org_id", "id"),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="high",
    ),
    "cloud_report_snapshots": TableSpec(
        classification="cloud_authoritative_now",
        recommended_cloud_target="cloud_report_snapshots",
        logical_key=("org_id", "id"),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="high",
    ),
    "cloud_report_revision_versions": TableSpec(
        classification="cloud_authoritative_now",
        recommended_cloud_target="cloud_report_revision_versions",
        logical_key=("org_id", "id"),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="high",
    ),
    "cloud_rescue_requests": TableSpec(
        classification="cloud_authoritative_now",
        recommended_cloud_target="cloud_rescue_requests",
        logical_key=("org_id", "id"),
        pending_entity_types=("rescue_request",),
        conflict_entity_types=("rescue_request",),
        rls_required=True,
        occ_required=True,
        audit_required=True,
        blocker_level="medium",
    ),
    "sync_queue": TableSpec(
        classification="migration_required_user_data",
        recommended_cloud_target="migration_cutover_queue",
        logical_key=("id",),
        rls_required=False,
        occ_required=False,
        audit_required=True,
        blocker_level="critical",
        notes="Pending and dead rows represent user changes not fully landed in cloud mirrors.",
    ),
    "audit_log": TableSpec(
        classification="migration_required_user_data",
        recommended_cloud_target="audit_log",
        logical_key=("id",),
        rls_required=True,
        occ_required=False,
        audit_required=True,
        blocker_level="high",
    ),
    "conflict_log": TableSpec(
        classification="migration_required_user_data",
        recommended_cloud_target="conflict_log",
        logical_key=("id",),
        rls_required=True,
        occ_required=False,
        audit_required=True,
        blocker_level="high",
    ),
    "settings": TableSpec(
        classification="local_runtime_private",
        recommended_cloud_target="settings partitioned by feature",
        logical_key=("k",),
        blocker_level="medium",
        notes="Contains mixed machine-local and user-local toggles; must be curated instead of bulk migrated.",
    ),
    "translation_cache": TableSpec(
        classification="do_not_migrate",
        recommended_cloud_target="none",
        logical_key=("src_hash",),
        blocker_level="low",
    ),
    "downloads_index": TableSpec(
        classification="do_not_migrate",
        recommended_cloud_target="none",
        logical_key=("record_id", "link_hash"),
        blocker_level="low",
    ),
    "split_cache_meta": TableSpec(
        classification="local_cache_rebuildable",
        recommended_cloud_target="none",
        logical_key=("excel_path",),
        blocker_level="low",
    ),
    "presenter_cache": TableSpec(
        classification="local_cache_rebuildable",
        recommended_cloud_target="none",
        logical_key=("cache_key",),
        blocker_level="low",
    ),
    "ocr_text_cache": TableSpec(
        classification="local_cache_rebuildable",
        recommended_cloud_target="none",
        logical_key=("file_hash",),
        blocker_level="low",
    ),
    "cost_code_embeddings": TableSpec(
        classification="local_cache_rebuildable",
        recommended_cloud_target="none",
        logical_key=("code", "text_kind", "model"),
        blocker_level="low",
    ),
}


def _ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _scalar_int(db: Database, sql: str, params: Sequence[object] = ()) -> int:
    row = db.fetchone(sql, params)
    if not row:
        return 0
    value = row[0]
    return int(value or 0)


def _table_exists(db: Database, table_name: str) -> bool:
    row = db.fetchone(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    )
    return row is not None


def _table_names(db: Database) -> list[str]:
    rows = db.fetchall(
        """
        SELECT name FROM sqlite_master
        WHERE type='table' AND name NOT LIKE 'sqlite_%'
        ORDER BY name
        """
    )
    names = [str(row["name"]) for row in rows]
    ordered: list[str] = []
    for name in _PRIORITY_TABLES:
        if name in names and name not in ordered:
            ordered.append(name)
    for name in names:
        if name not in ordered:
            ordered.append(name)
    return ordered


def _table_columns(db: Database, table_name: str) -> list[dict[str, object]]:
    rows = db.fetchall(f"PRAGMA table_info({_ident(table_name)})")
    return [
        {
            "name": str(row["name"]),
            "type": str(row["type"] or ""),
            "pk": int(row["pk"] or 0),
        }
        for row in rows
    ]


def _pk_columns(columns: Sequence[Mapping[str, object]]) -> tuple[str, ...]:
    return tuple(
        column["name"]
        for column in sorted(columns, key=lambda item: int(item["pk"] or 0))
        if int(column["pk"] or 0) > 0
    )


def _duplicate_key_count(db: Database, table_name: str, key_columns: Sequence[str]) -> int:
    if not key_columns:
        return 0
    grouped = ", ".join(_ident(column) for column in key_columns)
    sql = f"""
        SELECT COUNT(*) FROM (
            SELECT {grouped}, COUNT(*) AS dup_count
            FROM {_ident(table_name)}
            GROUP BY {grouped}
            HAVING COUNT(*) > 1
        )
    """
    return _scalar_int(db, sql)


def _tombstone_count(db: Database, table_name: str, column_names: set[str]) -> int:
    if "is_deleted" not in column_names:
        return 0
    return _scalar_int(
        db,
        f"SELECT COUNT(*) FROM {_ident(table_name)} WHERE COALESCE(is_deleted, 0) != 0",
    )


def _pending_sync_count(
    db: Database,
    entity_types: Sequence[str],
) -> int:
    if not entity_types:
        return 0
    placeholders = ", ".join("?" for _ in entity_types)
    sql = f"""
        SELECT COUNT(*) FROM sync_queue
        WHERE status='pending' AND entity_type IN ({placeholders})
    """
    return _scalar_int(db, sql, tuple(entity_types))


def _conflict_count(
    db: Database,
    entity_types: Sequence[str],
) -> int:
    if not entity_types:
        return 0
    placeholders = ", ".join("?" for _ in entity_types)
    sql = f"""
        SELECT COUNT(*) FROM conflict_log
        WHERE resolution IS NULL AND entity_type IN ({placeholders})
    """
    return _scalar_int(db, sql, tuple(entity_types))


def _cell_state_orphan_count(db: Database) -> int:
    if not _table_exists(db, "cell_state"):
        return 0
    if not _table_exists(db, "flow_transactions"):
        return _scalar_int(db, "SELECT COUNT(*) FROM cell_state WHERE COALESCE(is_deleted, 0)=0")
    record_rows = db.fetchall(
        """
        SELECT DISTINCT record_key
        FROM flow_transactions
        WHERE COALESCE(record_key, '') != ''
        """
    )
    active_record_ids = {
        record_id_for_key(str(row["record_key"] or ""))
        for row in record_rows
        if str(row["record_key"] or "").strip()
    }
    if not active_record_ids:
        return _scalar_int(db, "SELECT COUNT(*) FROM cell_state WHERE COALESCE(is_deleted, 0)=0")
    rows = db.fetchall(
        """
        SELECT record_id
        FROM cell_state
        WHERE COALESCE(is_deleted, 0)=0
        """
    )
    return sum(1 for row in rows if int(row["record_id"] or 0) not in active_record_ids)


def _orphan_reference_count(
    db: Database,
    orphan_checks: Sequence[OrphanCheck],
) -> int:
    total = 0
    for check in orphan_checks:
        if check.name == "missing_source_record_by_record_key_hash":
            total += _cell_state_orphan_count(db)
            continue
        total += _scalar_int(db, check.sql)
    return total


def _default_spec(table_name: str, pk_columns: Sequence[str]) -> TableSpec:
    if table_name.startswith("cloud_"):
        return TableSpec(
            classification="cloud_authoritative_now",
            recommended_cloud_target=table_name,
            logical_key=tuple(pk_columns),
            rls_required=True,
            occ_required=True,
            audit_required=True,
            blocker_level="medium",
        )
    return TableSpec(
        classification="migration_required_user_data",
        recommended_cloud_target=table_name,
        logical_key=tuple(pk_columns),
        blocker_level="medium",
    )


def build_cloud_migration_readiness(
    db: Database,
    *,
    database_path: str = "",
) -> CloudMigrationReadinessReport:
    generated_at = datetime.now(UTC).isoformat()
    tables: list[TableReadiness] = []
    class_counts: Counter[str] = Counter()
    blocker_counts: Counter[str] = Counter()
    row_total = 0

    for table_name in _table_names(db):
        columns = _table_columns(db, table_name)
        column_names = {str(column["name"]) for column in columns}
        pk_columns = _pk_columns(columns)
        spec = _TABLE_SPECS.get(table_name) or _default_spec(table_name, pk_columns)
        row_count = _scalar_int(db, f"SELECT COUNT(*) FROM {_ident(table_name)}")
        row_total += row_count
        readiness = TableReadiness(
            table_name=table_name,
            classification=spec.classification,
            row_count=row_count,
            primary_key=pk_columns,
            logical_key=tuple(spec.logical_key or pk_columns),
            duplicate_key_count=_duplicate_key_count(
                db,
                table_name,
                tuple(spec.logical_key or pk_columns),
            ),
            orphan_reference_count=_orphan_reference_count(db, spec.orphan_checks),
            tombstone_count=_tombstone_count(db, table_name, column_names),
            pending_sync_count=(
                _pending_sync_count(db, spec.pending_entity_types)
                if _table_exists(db, "sync_queue")
                else 0
            ),
            unresolved_conflict_count=(
                _conflict_count(db, spec.conflict_entity_types)
                if _table_exists(db, "conflict_log")
                else 0
            ),
            content_hash_available="content_hash" in column_names,
            recommended_cloud_target=spec.recommended_cloud_target,
            rls_required=spec.rls_required,
            occ_required=spec.occ_required,
            audit_required=spec.audit_required,
            blocker_level=spec.blocker_level,
            notes=spec.notes,
        )
        tables.append(readiness)
        class_counts[readiness.classification] += 1
        blocker_counts[readiness.blocker_level] += 1

    summary = {
        "table_count": len(tables),
        "total_rows": row_total,
        "classification_counts": dict(class_counts),
        "blocker_counts": dict(blocker_counts),
        "blocker_tables": {
            level: [table.table_name for table in tables if table.blocker_level == level]
            for level in ("critical", "high", "medium", "low", "none")
        },
        "critical_tables": [
            table.table_name for table in tables if table.blocker_level == "critical"
        ],
        "pending_sync_tables": [
            table.table_name for table in tables if table.pending_sync_count > 0
        ],
        "conflict_tables": [
            table.table_name
            for table in tables
            if table.unresolved_conflict_count > 0
        ],
        "orphan_tables": [
            table.table_name for table in tables if table.orphan_reference_count > 0
        ],
    }
    return CloudMigrationReadinessReport(
        generated_at=generated_at,
        database_path=database_path,
        schema_version=SCHEMA_VERSION,
        tables=tuple(tables),
        summary=summary,
    )


def render_cloud_migration_markdown(report: CloudMigrationReadinessReport) -> str:
    lines = [
        "# Cloud Migration Readiness",
        "",
        f"- Generated at: `{report.generated_at}`",
        f"- Database: `{report.database_path}`",
        f"- Schema version: `{report.schema_version}`",
        f"- Tables scanned: `{report.summary.get('table_count', 0)}`",
        f"- Total rows scanned: `{report.summary.get('total_rows', 0)}`",
        "",
        "## Classification Summary",
        "",
        "| Classification | Count |",
        "| --- | ---: |",
    ]
    for key, count in sorted(
        dict(report.summary.get("classification_counts", {})).items(),
        key=lambda item: item[0],
    ):
        lines.append(f"| `{key}` | {count} |")
    lines.extend(
        [
            "",
            "## Table Detail",
            "",
            "| Table | Class | Rows | PK | Logical key | Duplicates | Orphans | Tombstones | Pending sync | Conflicts | Cloud target | Blocker |",
            "| --- | --- | ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | --- | --- |",
        ]
    )
    for table in report.tables:
        lines.append(
            "| "
            + " | ".join(
                [
                    f"`{table.table_name}`",
                    f"`{table.classification}`",
                    str(table.row_count),
                    f"`{', '.join(table.primary_key) or '-'}`",
                    f"`{', '.join(table.logical_key) or '-'}`",
                    str(table.duplicate_key_count),
                    str(table.orphan_reference_count),
                    str(table.tombstone_count),
                    str(table.pending_sync_count),
                    str(table.unresolved_conflict_count),
                    f"`{table.recommended_cloud_target}`",
                    f"`{table.blocker_level}`",
                ]
            )
            + " |"
        )
    blockers = report.summary.get("critical_tables", [])
    if blockers:
        lines.extend(["", "## Critical Blockers", ""])
        for table_name in blockers:
            lines.append(f"- `{table_name}`")
    high_blockers = [
        table_name
        for table_name in report.summary.get("blocker_tables", {}).get("high", [])
        if table_name not in blockers
    ]
    if high_blockers:
        lines.extend(["", "## High Blockers", ""])
        for table_name in high_blockers:
            lines.append(f"- `{table_name}`")
    pending_tables = report.summary.get("pending_sync_tables", [])
    if pending_tables:
        lines.extend(["", "## Tables With Pending Sync", ""])
        for table_name in pending_tables:
            lines.append(f"- `{table_name}`")
    conflict_tables = report.summary.get("conflict_tables", [])
    if conflict_tables:
        lines.extend(["", "## Tables With Unresolved Conflicts", ""])
        for table_name in conflict_tables:
            lines.append(f"- `{table_name}`")
    orphan_tables = report.summary.get("orphan_tables", [])
    if orphan_tables:
        lines.extend(["", "## Tables With Orphans", ""])
        for table_name in orphan_tables:
            lines.append(f"- `{table_name}`")
    return "\n".join(lines) + "\n"


def write_cloud_migration_readiness_report(
    report: CloudMigrationReadinessReport,
    *,
    root: str | None = None,
    timestamp: str | None = None,
) -> tuple[str, str]:
    stamp = timestamp or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    base = diagnostics_dir(root)
    json_path = os.path.join(base, f"cloud_migration_readiness_{stamp}.json")
    markdown_path = os.path.join(base, f"cloud_migration_readiness_{stamp}.md")
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(report.to_dict(), handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    with open(markdown_path, "w", encoding="utf-8") as handle:
        handle.write(render_cloud_migration_markdown(report))
    return json_path, markdown_path
