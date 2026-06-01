"""Report version and snapshot service for the UI redesign."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..db import AuditLogDAO, Database, SyncQueueDAO
from ..master_data_sync import LOCAL_ORG_ID
from .project_views import CostSummaryPresenter

REPORT_TYPE_WEEKLY = "weekly"
REPORT_TYPE_MONTHLY = "monthly"
SCOPE_GLOBAL = "global"
SCOPE_PROJECT_ID = "project_id"
SCOPE_COST_OWNER = "cost_owner"
SCOPE_PROJECT_TYPE = "project_type"


@dataclass(frozen=True)
class ReportScope:
    scope_type: str = SCOPE_GLOBAL
    scope_key: str = ""


@dataclass(frozen=True)
class GeneratedReport:
    report_version_id: str
    revision_id: str
    snapshot_id: str
    revision_label: str
    snapshot: Mapping[str, Any]


@dataclass(frozen=True)
class ReportTimeVersion:
    report_version_id: str
    report_type: str
    scope_type: str
    scope_key: str
    period_key: str
    generated_by: str
    generated_at: str
    revision_count: int
    latest_revision_label: str
    latest_created_at: str


@dataclass(frozen=True)
class ReportRevisionEntry:
    report_version_id: str
    revision_id: str
    snapshot_id: str
    revision_label: str
    created_at: str
    created_by: str


class ReportService:
    """Generate immutable weekly/monthly report snapshots."""

    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.org_id = org_id
        self.audit = AuditLogDAO(db)
        self.sync_queue = SyncQueueDAO(db)

    def generate_report(
        self,
        *,
        report_type: str,
        period_key: str,
        scope: ReportScope | None = None,
        generated_by: str = "local",
        source_version_info: Mapping[str, Any] | None = None,
        warnings: tuple[str, ...] = (),
    ) -> GeneratedReport:
        if report_type not in {REPORT_TYPE_WEEKLY, REPORT_TYPE_MONTHLY}:
            raise ValueError(f"Unsupported report type: {report_type}")
        scope = scope or ReportScope()
        report_version_id = self._report_version_id(report_type, period_key, scope, generated_by)
        revision_label = self._next_revision_label(report_version_id)
        revision_id = str(uuid.uuid4())
        snapshot_id = str(uuid.uuid4())
        generated_at = str(time.time())
        snapshot = self._build_snapshot(
            report_type=report_type,
            period_key=period_key,
            scope=scope,
            generated_by=generated_by,
            generated_at=generated_at,
            source_version_info=source_version_info or {},
            warnings=warnings,
        )
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO cloud_report_versions(
                    id, org_id, report_type, scope_type, scope_key, period_key,
                    generated_by, generated_at, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    report_version_id,
                    self.org_id,
                    report_type,
                    scope.scope_type,
                    scope.scope_key,
                    period_key,
                    generated_by,
                    generated_at,
                    generated_at,
                    generated_at,
                ),
            )
            conn.execute(
                """
                INSERT INTO cloud_report_revision_versions(
                    id, org_id, report_version_id, revision_label, created_at,
                    created_by, updated_at
                ) VALUES(?,?,?,?,?,?,?)
                """,
                (
                    revision_id,
                    self.org_id,
                    report_version_id,
                    revision_label,
                    generated_at,
                    generated_by,
                    generated_at,
                ),
            )
            conn.execute(
                """
                INSERT INTO cloud_report_snapshots(
                    id, org_id, report_revision_id, snapshot_json, created_at,
                    created_by, updated_at
                ) VALUES(?,?,?,?,?,?,?)
                """,
                (
                    snapshot_id,
                    self.org_id,
                    revision_id,
                    json.dumps(snapshot, ensure_ascii=False, sort_keys=True),
                    generated_at,
                    generated_by,
                    generated_at,
                ),
            )
        self.audit.append(
            entity_type="report",
            entity_key=revision_id,
            field_key="report_revision_id",
            old_value="",
            new_value=revision_id,
            action="generate",
            source_window="reports",
            created_by=generated_by,
            payload={"report_version_id": report_version_id, "revision_label": revision_label},
        )
        self.sync_queue.enqueue(
            entity_type="report_revision",
            entity_key=revision_id,
            action="upsert",
            payload={"org_id": self.org_id, "report_version_id": report_version_id},
        )
        return GeneratedReport(
            report_version_id, revision_id, snapshot_id, revision_label, snapshot
        )

    def get_snapshot(self, snapshot_id: str) -> Mapping[str, Any]:
        row = self.db.fetchone(
            """
            SELECT snapshot_json FROM cloud_report_snapshots
            WHERE org_id=? AND id=? AND is_deleted=0
            """,
            (self.org_id, snapshot_id),
        )
        if not row:
            return {}
        return json.loads(row["snapshot_json"] or "{}")

    def list_report_versions(
        self,
        *,
        report_type: str = "",
        scope: ReportScope | None = None,
    ) -> list[ReportTimeVersion]:
        where = ["rv.org_id=?", "rv.is_deleted=0"]
        params: list[Any] = [self.org_id]
        if report_type:
            where.append("rv.report_type=?")
            params.append(report_type)
        if scope is not None:
            where.append("rv.scope_type=?")
            where.append("rv.scope_key=?")
            params.extend([scope.scope_type, scope.scope_key])
        rows = self.db.fetchall(
            f"""
            SELECT
                rv.id AS report_version_id,
                rv.report_type,
                rv.scope_type,
                rv.scope_key,
                rv.period_key,
                rv.generated_by,
                rv.generated_at,
                COUNT(rr.id) AS revision_count,
                (
                    SELECT rr2.revision_label
                    FROM cloud_report_revision_versions rr2
                    WHERE rr2.report_version_id=rv.id AND rr2.is_deleted=0
                    ORDER BY rr2.created_at DESC
                    LIMIT 1
                ) AS latest_revision_label,
                MAX(rr.created_at) AS latest_created_at
            FROM cloud_report_versions rv
            LEFT JOIN cloud_report_revision_versions rr
              ON rr.report_version_id=rv.id AND rr.is_deleted=0
            WHERE {" AND ".join(where)}
            GROUP BY rv.id
            ORDER BY rv.period_key DESC, latest_created_at DESC
            """,
            tuple(params),
        )
        return [
            ReportTimeVersion(
                report_version_id=row["report_version_id"],
                report_type=row["report_type"] or "",
                scope_type=row["scope_type"] or "",
                scope_key=row["scope_key"] or "",
                period_key=row["period_key"] or "",
                generated_by=row["generated_by"] or "",
                generated_at=row["generated_at"] or "",
                revision_count=int(row["revision_count"] or 0),
                latest_revision_label=row["latest_revision_label"] or "",
                latest_created_at=row["latest_created_at"] or "",
            )
            for row in rows
        ]

    def list_report_revisions(self, report_version_id: str) -> list[ReportRevisionEntry]:
        rows = self.db.fetchall(
            """
            SELECT
                rr.report_version_id,
                rr.id AS revision_id,
                rr.revision_label,
                rr.created_at,
                rr.created_by,
                rs.id AS snapshot_id
            FROM cloud_report_revision_versions rr
            JOIN cloud_report_snapshots rs ON rs.report_revision_id = rr.id
            WHERE rr.org_id=?
              AND rr.report_version_id=?
              AND rr.is_deleted=0
              AND rs.is_deleted=0
            ORDER BY rr.created_at ASC
            """,
            (self.org_id, report_version_id),
        )
        return [
            ReportRevisionEntry(
                report_version_id=row["report_version_id"] or "",
                revision_id=row["revision_id"] or "",
                snapshot_id=row["snapshot_id"] or "",
                revision_label=row["revision_label"] or "",
                created_at=row["created_at"] or "",
                created_by=row["created_by"] or "",
            )
            for row in rows
        ]

    def snapshot_sections(self, snapshot_id: str) -> Mapping[str, Any]:
        snapshot = self.get_snapshot(snapshot_id)
        if not snapshot:
            return {
                "summary": [],
                "project_details": [],
                "period_changes": [],
                "risk_exceptions": [],
                "data_sources": [],
                "raw_json": {},
            }
        previous = self._previous_snapshot(snapshot_id)
        return {
            "summary": _summary_section(snapshot),
            "project_details": _project_detail_section(snapshot),
            "period_changes": _period_change_section(snapshot, previous),
            "risk_exceptions": _risk_exception_section(snapshot),
            "data_sources": _data_source_section(snapshot),
            "raw_json": snapshot,
        }

    def configure_schedule(
        self,
        *,
        report_type: str,
        scope: ReportScope | None = None,
        enabled: bool,
        frequency: str,
        run_time: str,
        updated_by: str = "local",
    ) -> None:
        if report_type not in {REPORT_TYPE_WEEKLY, REPORT_TYPE_MONTHLY}:
            raise ValueError(f"Unsupported report type: {report_type}")
        scope = scope or ReportScope()
        definition_id = self._ensure_report_definition(report_type, scope, updated_by)
        row = self.db.fetchone(
            """
            SELECT definition_json FROM cloud_report_definitions
            WHERE org_id=? AND id=? AND is_deleted=0
            """,
            (self.org_id, definition_id),
        )
        definition = json.loads(row["definition_json"] or "{}") if row else {}
        definition["schedule"] = {
            "enabled": bool(enabled),
            "frequency": frequency,
            "run_time": run_time,
            "updated_by": updated_by,
            "updated_at": str(time.time()),
        }
        self.db.execute(
            """
            UPDATE cloud_report_definitions
            SET definition_json=?, updated_at=?, updated_by=?
            WHERE org_id=? AND id=?
            """,
            (
                json.dumps(definition, ensure_ascii=False, sort_keys=True),
                str(time.time()),
                updated_by,
                self.org_id,
                definition_id,
            ),
        )

    def schedule_config(
        self,
        *,
        report_type: str,
        scope: ReportScope | None = None,
    ) -> Mapping[str, Any]:
        scope = scope or ReportScope()
        definition_id = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"{self.org_id}:{report_type}:{scope.scope_type}:{scope.scope_key}",
            )
        )
        row = self.db.fetchone(
            """
            SELECT definition_json FROM cloud_report_definitions
            WHERE org_id=? AND id=? AND is_deleted=0
            """,
            (self.org_id, definition_id),
        )
        if not row:
            return {"enabled": False, "frequency": "weekly", "run_time": "09:00"}
        definition = json.loads(row["definition_json"] or "{}")
        return definition.get(
            "schedule",
            {"enabled": False, "frequency": "weekly", "run_time": "09:00"},
        )

    def list_project_weekly_reports(self, project_id: str) -> list[Mapping[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT
                rv.id AS report_version_id,
                rv.period_key,
                rr.id AS revision_id,
                rr.revision_label,
                rs.id AS snapshot_id,
                rr.created_at
            FROM cloud_report_versions rv
            JOIN cloud_report_revision_versions rr ON rr.report_version_id = rv.id
            JOIN cloud_report_snapshots rs ON rs.report_revision_id = rr.id
            WHERE rv.org_id=?
              AND rv.report_type=?
              AND rv.scope_type=?
              AND rv.scope_key=?
              AND rv.is_deleted=0
              AND rr.is_deleted=0
              AND rs.is_deleted=0
            ORDER BY rv.period_key DESC, rr.created_at ASC
            """,
            (self.org_id, REPORT_TYPE_WEEKLY, SCOPE_PROJECT_ID, project_id),
        )
        return [{key: row[key] for key in row.keys()} for row in rows]

    def _previous_snapshot(self, snapshot_id: str) -> Mapping[str, Any]:
        current = self.db.fetchone(
            """
            SELECT rr.report_version_id, rr.created_at
            FROM cloud_report_snapshots rs
            JOIN cloud_report_revision_versions rr ON rr.id = rs.report_revision_id
            WHERE rs.org_id=? AND rs.id=? AND rs.is_deleted=0 AND rr.is_deleted=0
            """,
            (self.org_id, snapshot_id),
        )
        if not current:
            return {}
        previous = self.db.fetchone(
            """
            SELECT rs.snapshot_json
            FROM cloud_report_revision_versions rr
            JOIN cloud_report_snapshots rs ON rs.report_revision_id = rr.id
            WHERE rr.org_id=?
              AND rr.report_version_id=?
              AND rr.created_at < ?
              AND rr.is_deleted=0
              AND rs.is_deleted=0
            ORDER BY rr.created_at DESC
            LIMIT 1
            """,
            (self.org_id, current["report_version_id"], current["created_at"]),
        )
        if not previous:
            return {}
        return json.loads(previous["snapshot_json"] or "{}")

    def _report_version_id(
        self,
        report_type: str,
        period_key: str,
        scope: ReportScope,
        generated_by: str,
    ) -> str:
        existing = self.db.fetchone(
            """
            SELECT id FROM cloud_report_versions
            WHERE org_id=? AND report_type=? AND scope_type=? AND scope_key=?
              AND period_key=? AND is_deleted=0
            """,
            (self.org_id, report_type, scope.scope_type, scope.scope_key, period_key),
        )
        if existing:
            return existing["id"]
        definition_id = self._ensure_report_definition(report_type, scope, generated_by)
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{self.org_id}:{definition_id}:{period_key}"))

    def _ensure_report_definition(
        self,
        report_type: str,
        scope: ReportScope,
        generated_by: str,
    ) -> str:
        definition_key = f"{report_type}:{scope.scope_type}:{scope.scope_key}"
        definition_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{self.org_id}:{definition_key}"))
        now = str(time.time())
        self.db.execute(
            """
            INSERT OR IGNORE INTO cloud_report_definitions(
                id, org_id, report_type, definition_json, created_at, created_by, updated_at
            ) VALUES(?,?,?,?,?,?,?)
            """,
            (
                definition_id,
                self.org_id,
                report_type,
                json.dumps(
                    {"scope_type": scope.scope_type, "scope_key": scope.scope_key},
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                now,
                generated_by,
                now,
            ),
        )
        return definition_id

    def _next_revision_label(self, report_version_id: str) -> str:
        row = self.db.fetchone(
            """
            SELECT COUNT(*) AS n FROM cloud_report_revision_versions
            WHERE org_id=? AND report_version_id=? AND is_deleted=0
            """,
            (self.org_id, report_version_id),
        )
        return f"v{int(row['n'] if row else 0) + 1}"

    def _build_snapshot(
        self,
        *,
        report_type: str,
        period_key: str,
        scope: ReportScope,
        generated_by: str,
        generated_at: str,
        source_version_info: Mapping[str, Any],
        warnings: tuple[str, ...],
    ) -> Mapping[str, Any]:
        cost_summary_rows = self._scoped_cost_summary(scope)
        summary = _summary_totals(cost_summary_rows)
        return {
            "metadata": {
                "report_type": report_type,
                "period_key": period_key,
                "generated_by": generated_by,
                "generated_at": generated_at,
            },
            "scope": {"scope_type": scope.scope_type, "scope_key": scope.scope_key},
            "source_version_info": dict(source_version_info),
            "budget_import_batches": self._budget_import_batches(),
            "cost_summary_snapshot": cost_summary_rows,
            "summary": summary,
            "warnings": list(warnings),
            "exceptions": _snapshot_exceptions(cost_summary_rows),
        }

    def _scoped_cost_summary(self, scope: ReportScope) -> list[Mapping[str, Any]]:
        rows = CostSummaryPresenter(self.db, org_id=self.org_id).build_view().confirmed_rows
        out = []
        for row in rows:
            values = dict(row.values)
            if (
                scope.scope_type == SCOPE_PROJECT_ID
                and values.get("summary_project_id") != scope.scope_key
            ):
                continue
            if (
                scope.scope_type == SCOPE_COST_OWNER
                and values.get("summary_cost_owner") != scope.scope_key
            ):
                continue
            if (
                scope.scope_type == SCOPE_PROJECT_TYPE
                and values.get("summary_project_type") != scope.scope_key
            ):
                continue
            out.append(values)
        return out

    def _budget_import_batches(self) -> list[Mapping[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT id, file_name, file_hash, imported_by, imported_at
            FROM cloud_budget_import_batches
            WHERE org_id=? AND is_deleted=0
            ORDER BY imported_at ASC
            """,
            (self.org_id,),
        )
        return [{key: row[key] for key in row.keys()} for row in rows]


def _summary_totals(rows: list[Mapping[str, Any]]) -> Mapping[str, Any]:
    amount_keys = (
        "summary_budget_amount",
        "summary_incurred_cost",
        "summary_pending_cost",
        "summary_dynamic_cost",
        "summary_paid_amount",
        "summary_budget_overrun",
        "summary_remaining_payment",
    )
    totals = {"project_count": len(rows)}
    for key in amount_keys:
        totals[key] = round(sum(_to_float(row.get(key)) for row in rows), 2)
    totals["missing_budget_count"] = sum(
        1 for row in rows if not _to_float(row.get("summary_budget_amount"))
    )
    totals["missing_area_count"] = sum(1 for row in rows if not _to_float(row.get("summary_area")))
    totals["mapping_warning_count"] = sum(1 for row in rows if row.get("summary_mapping_status"))
    return totals


def _summary_section(snapshot: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    summary = snapshot.get("summary", {})
    labels = {
        "project_count": "项目数",
        "summary_budget_amount": "预算合计",
        "summary_dynamic_cost": "动态成本合计",
        "summary_incurred_cost": "已发生成本合计",
        "summary_pending_cost": "待发生成本合计",
        "summary_paid_amount": "已支付合计",
        "summary_budget_overrun": "超支合计",
        "summary_remaining_payment": "剩余待支付合计",
        "missing_budget_count": "预算缺失项目数",
        "missing_area_count": "面积缺失项目数",
        "mapping_warning_count": "待确认映射数",
    }
    return [
        {"metric": key, "label": label, "value": summary.get(key, 0)}
        for key, label in labels.items()
    ]


def _project_detail_section(snapshot: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    keys = (
        "summary_project_id",
        "summary_project_name",
        "summary_cost_owner",
        "summary_project_type",
        "summary_budget_amount",
        "summary_dynamic_cost",
        "summary_incurred_cost",
        "summary_pending_cost",
        "summary_paid_amount",
        "summary_budget_overrun",
        "summary_mapping_status",
    )
    rows = []
    for row in snapshot.get("cost_summary_snapshot", []):
        rows.append({key: row.get(key, "") for key in keys})
    return rows


def _period_change_section(
    snapshot: Mapping[str, Any],
    previous: Mapping[str, Any],
) -> list[Mapping[str, Any]]:
    if not previous:
        return [{"field": "baseline", "label": "本时间版本首个修订", "old": "", "new": "无上一修订"}]
    current_summary = snapshot.get("summary", {})
    previous_summary = previous.get("summary", {})
    rows = []
    for key, label in (
        ("project_count", "项目数"),
        ("summary_budget_amount", "预算合计"),
        ("summary_dynamic_cost", "动态成本合计"),
        ("summary_paid_amount", "已支付合计"),
        ("summary_budget_overrun", "超支合计"),
        ("missing_budget_count", "预算缺失项目数"),
        ("missing_area_count", "面积缺失项目数"),
    ):
        old = previous_summary.get(key, 0)
        new = current_summary.get(key, 0)
        if old != new:
            rows.append({"field": key, "label": label, "old": old, "new": new})
    return rows or [{"field": "no_change", "label": "与上一修订相比无汇总变化", "old": "", "new": ""}]


def _risk_exception_section(snapshot: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    labels = {
        "budget_overrun": "预算超支",
        "missing_budget": "预算缺失",
        "missing_area": "面积缺失",
    }
    rows = [
        {
            "project_id": item.get("project_id", ""),
            "type": item.get("type", ""),
            "label": labels.get(item.get("type"), item.get("type", "")),
        }
        for item in snapshot.get("exceptions", [])
    ]
    for warning in snapshot.get("warnings", []):
        rows.append({"project_id": "", "type": "warning", "label": warning})
    return rows


def _data_source_section(snapshot: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    metadata = snapshot.get("metadata", {})
    scope = snapshot.get("scope", {})
    rows = [
        {"source": "report_type", "value": metadata.get("report_type", "")},
        {"source": "period_key", "value": metadata.get("period_key", "")},
        {"source": "generated_by", "value": metadata.get("generated_by", "")},
        {"source": "generated_at", "value": metadata.get("generated_at", "")},
        {"source": "scope", "value": f"{scope.get('scope_type', '')}:{scope.get('scope_key', '')}"},
    ]
    for key, value in snapshot.get("source_version_info", {}).items():
        rows.append({"source": f"source_version:{key}", "value": value})
    for batch in snapshot.get("budget_import_batches", []):
        rows.append(
            {
                "source": f"budget_batch:{batch.get('id', '')}",
                "value": f"{batch.get('file_name', '')} / {batch.get('imported_at', '')}",
            }
        )
    return rows


def _snapshot_exceptions(rows: list[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    exceptions = []
    for row in rows:
        project_id = row.get("summary_project_id")
        if _to_float(row.get("summary_budget_overrun")) > 0:
            exceptions.append({"project_id": project_id, "type": "budget_overrun"})
        if not _to_float(row.get("summary_budget_amount")):
            exceptions.append({"project_id": project_id, "type": "missing_budget"})
        if not _to_float(row.get("summary_area")):
            exceptions.append({"project_id": project_id, "type": "missing_area"})
    return exceptions


def _to_float(value: Any) -> float:
    try:
        return float(str(value or "0").replace(",", "").strip() or 0.0)
    except (TypeError, ValueError):
        return 0.0
