"""Retired SQLite business adapters retained for migration and tests only.

They are not shipping-reachable in CostFlow 2.2.2; shared-business mutations
must traverse the typed cloud API and PostgreSQL authority.
"""

from __future__ import annotations

from collections.abc import Mapping
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from ..db import AuditLogDAO, ConflictLogDAO, Database, MasterDataMirrorDAO, SyncQueueDAO
from ..master_data_sync import LOCAL_ORG_ID
from . import conflict_resolution
from .master_data_edit import ProjectMasterRecord, derive_parent_id
from .permissions import ACTION_EDIT_BUSINESS, PermissionService
from .ports import (
    AuditEvent,
    BusinessMutationPort,
    CacheStatusPort,
    ConflictEntry,
    ConflictMutationPort,
    CostSummaryReadPort,
    MigrationAuditPort,
    PermissionCheck,
    PermissionReadPort,
    ProjectIdentity,
    ProjectMutationPort,
    ProjectReadPort,
    SyncStatusReadPort,
    SyncStatusSnapshot,
    VendorIdentity,
    VendorMutationPort,
    VendorReadPort,
)


def _emit_perf(label: str, *, start: float | None = None, **fields: object) -> None:
    try:
        from . import perf_log

        elapsed_ms = None if start is None else (time.perf_counter() - start) * 1000.0
        perf_log.emit(label, elapsed_ms, **fields)
    except Exception:
        pass


def _label_segment(value: str) -> str:
    text = str(value or "").strip().replace(" ", "_")
    return text or "unknown"


def _project_identity(row) -> ProjectIdentity:
    record = ProjectMasterRecord.from_row(row)
    return ProjectIdentity(
        project_uid=record.project_id,
        project_number=record.project_number,
        project_name=record.project_name,
        explicit_parent_uid=record.explicit_parent,
        is_sub_row=bool(record.explicit_parent or derive_parent_id(record.project_number)),
    )


def _vendor_identity(row) -> VendorIdentity:
    vendor_uid = str(row["vendor_id"] or "").strip()
    return VendorIdentity(
        vendor_uid=vendor_uid,
        vendor_number=str(row["vendor_number"] if row["vendor_number"] is not None else vendor_uid).strip(),
        vendor_name=str(row["vendor_name"] or ""),
        payee_name=str(row["vendor_name"] or ""),
        scope_of_work=str(row["scope_of_work"] or ""),
    )


class SQLiteProjectRepositoryAdapter(ProjectReadPort, ProjectMutationPort):
    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.org_id = org_id
        self.dao = MasterDataMirrorDAO(db)

    def get_project(self, project_uid: str) -> ProjectIdentity | None:
        start = time.perf_counter()
        try:
            row = next(
                (
                    item
                    for item in self.dao.list_projects(self.org_id)
                    if str(item["project_id"] or "").strip() == str(project_uid or "").strip()
                ),
                None,
            )
            return _project_identity(row) if row is not None else None
        finally:
            _emit_perf("repository.project.read", start=start, operation="get_project")

    def list_projects(self) -> tuple[ProjectIdentity, ...]:
        start = time.perf_counter()
        try:
            return tuple(_project_identity(row) for row in self.dao.list_projects(self.org_id))
        finally:
            _emit_perf("repository.project.read", start=start, operation="list_projects")

    def rename_project(self, *, project_uid: str, project_name: str) -> ProjectIdentity:
        start = time.perf_counter()
        try:
            current = self._require(project_uid)
            self.dao.upsert_project(
                self.org_id,
                current.project_uid,
                str(project_name or "").strip(),
                current.explicit_parent_uid,
            )
            return self._require(project_uid)
        finally:
            _emit_perf("repository.project.write", start=start, operation="rename_project")

    def set_project_number(self, *, project_uid: str, project_number: str) -> ProjectIdentity:
        start = time.perf_counter()
        try:
            self.dao.update_project_number(
                self.org_id,
                str(project_uid or "").strip(),
                str(project_number or "").strip(),
            )
            return self._require(project_uid)
        finally:
            _emit_perf("repository.project.write", start=start, operation="set_project_number")

    def set_project_sub_row(self, *, project_uid: str, is_sub_row: bool) -> ProjectIdentity:
        start = time.perf_counter()
        try:
            current = self._require(project_uid)
            parent = (derive_parent_id(current.project_number) or "__child__") if is_sub_row else ""
            self.dao.upsert_project(self.org_id, current.project_uid, current.project_name, parent)
            return self._require(project_uid)
        finally:
            _emit_perf("repository.project.write", start=start, operation="set_project_sub_row")

    def _require(self, project_uid: str) -> ProjectIdentity:
        project = self.get_project(project_uid)
        if project is None:
            raise ValueError(f"Unknown project_uid: {project_uid}")
        return project


class SQLiteVendorRepositoryAdapter(VendorReadPort, VendorMutationPort):
    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.org_id = org_id
        self.dao = MasterDataMirrorDAO(db)

    def get_vendor(self, vendor_uid: str) -> VendorIdentity | None:
        start = time.perf_counter()
        try:
            row = next(
                (
                    item
                    for item in self.dao.list_vendors(self.org_id)
                    if str(item["vendor_id"] or "").strip() == str(vendor_uid or "").strip()
                ),
                None,
            )
            return _vendor_identity(row) if row is not None else None
        finally:
            _emit_perf("repository.vendor.read", start=start, operation="get_vendor")

    def list_vendors(self) -> tuple[VendorIdentity, ...]:
        start = time.perf_counter()
        try:
            return tuple(_vendor_identity(row) for row in self.dao.list_vendors(self.org_id))
        finally:
            _emit_perf("repository.vendor.read", start=start, operation="list_vendors")

    def create_vendor(self, *, vendor_number: str = "", vendor_name: str = "") -> VendorIdentity:
        start = time.perf_counter()
        try:
            vendor_uid = f"vendor-{uuid.uuid4().hex}"
            self.dao.upsert_vendor(
                self.org_id,
                vendor_uid,
                str(vendor_name or "").strip(),
                vendor_number=str(vendor_number or "").strip(),
            )
            return self._require(vendor_uid)
        finally:
            _emit_perf("repository.vendor.write", start=start, operation="create_vendor")

    def rename_vendor(self, *, vendor_uid: str, vendor_name: str) -> VendorIdentity:
        start = time.perf_counter()
        try:
            self.dao.upsert_vendor(
                self.org_id,
                str(vendor_uid or "").strip(),
                str(vendor_name or "").strip(),
            )
            return self._require(vendor_uid)
        finally:
            _emit_perf("repository.vendor.write", start=start, operation="rename_vendor")

    def set_vendor_number(self, *, vendor_uid: str, vendor_number: str) -> VendorIdentity:
        start = time.perf_counter()
        try:
            self.dao.update_vendor_number(
                self.org_id,
                str(vendor_uid or "").strip(),
                str(vendor_number or "").strip(),
            )
            return self._require(vendor_uid)
        finally:
            _emit_perf("repository.vendor.write", start=start, operation="set_vendor_number")

    def set_vendor_scope(self, *, vendor_uid: str, scope_of_work: str) -> VendorIdentity:
        start = time.perf_counter()
        try:
            self.dao.set_vendor_scope(
                self.org_id,
                str(vendor_uid or "").strip(),
                str(scope_of_work or "").strip(),
            )
            return self._require(vendor_uid)
        finally:
            _emit_perf("repository.vendor.write", start=start, operation="set_vendor_scope")

    def _require(self, vendor_uid: str) -> VendorIdentity:
        vendor = self.get_vendor(vendor_uid)
        if vendor is None:
            raise ValueError(f"Unknown vendor_uid: {vendor_uid}")
        return vendor


class SQLitePermissionReadAdapter(PermissionReadPort):
    def __init__(self, db: Database):
        self.service = PermissionService(db)

    def can_edit_business(self, *, actor_user_id: str, project_uid: str = "") -> PermissionCheck:
        start = time.perf_counter()
        try:
            scope = {"project_id": project_uid} if project_uid else None
            decision = self.service.check(actor_user_id, ACTION_EDIT_BUSINESS, scope=scope)
            return PermissionCheck(allowed=decision.allowed, reason=decision.reason)
        finally:
            _emit_perf("repository.permissions.read", start=start, operation="can_edit_business")


class SQLiteSyncStatusAdapter(SyncStatusReadPort):
    def __init__(self, db: Database):
        self.db = db
        self.queue = SyncQueueDAO(db)
        self.conflicts = ConflictLogDAO(db)

    def get_sync_status(self) -> SyncStatusSnapshot:
        start = time.perf_counter()
        try:
            row = self.db.fetchone("SELECT COUNT(*) AS n FROM sync_queue WHERE status='pending'")
            pending = int(row["n"] if row else 0)
            return SyncStatusSnapshot(
                pending_count=pending,
                dead_count=self.queue.dead_count(),
                conflict_count=self.conflicts.unresolved_count(),
            )
        finally:
            _emit_perf("repository.sync_status.read", start=start, operation="get_sync_status")


class SQLiteCostSummaryReadAdapter(CostSummaryReadPort):
    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.org_id = org_id

    def project_profile_snapshot(self, project_uid: str) -> Mapping[str, Any] | None:
        start = time.perf_counter()
        try:
            row = self.db.fetchone(
                """
                SELECT * FROM cloud_project_profile
                WHERE org_id=? AND project_id=? AND COALESCE(is_deleted,0)=0
                """,
                (self.org_id, str(project_uid or "").strip()),
            )
            return {key: row[key] for key in row.keys()} if row is not None else None
        finally:
            _emit_perf("repository.cost_summary.read", start=start, operation="project_profile_snapshot")


class SQLiteBusinessMutationAdapter(BusinessMutationPort):
    def __init__(self, db: Database):
        self.queue = SyncQueueDAO(db)
        self.audit = AuditLogDAO(db)

    def enqueue_sync(
        self,
        *,
        entity_type: str,
        entity_key: str,
        action: str,
        payload: Mapping[str, Any],
    ) -> None:
        start = time.perf_counter()
        try:
            self.queue.enqueue(
                entity_type=entity_type,
                entity_key=entity_key,
                action=action,
                payload=dict(payload),
            )
        finally:
            _emit_perf("repository.business_mutation.write", start=start, operation="enqueue_sync")

    def append_audit(self, event: AuditEvent) -> None:
        start = time.perf_counter()
        try:
            self.audit.append(
                entity_type=event.entity_type,
                entity_key=event.entity_key,
                action=event.action,
                field_key=event.field_key,
                old_value=event.old_value,
                new_value=event.new_value,
                source_window=event.source_window,
                created_by=event.actor_user_id,
                project_id=event.project_uid,
                project_name=event.project_name,
                payload=dict(event.payload),
            )
        finally:
            _emit_perf("repository.business_mutation.write", start=start, operation="append_audit")


class SQLiteConflictMutationAdapter(ConflictMutationPort):
    def __init__(self, db: Database):
        self.db = db

    def adopt_cloud(self, conflict: ConflictEntry, *, resolved_by: str) -> None:
        start = time.perf_counter()
        try:
            conflict_resolution.adopt_cloud(self.db, _conflict_dict(conflict), resolved_by=resolved_by)
        finally:
            _emit_perf("repository.conflict.write", start=start, operation="adopt_cloud")

    def force_local_over_cloud(self, conflict: ConflictEntry, *, resolved_by: str) -> bool:
        start = time.perf_counter()
        try:
            return conflict_resolution.force_local_over_cloud(
                self.db,
                _conflict_dict(conflict),
                resolved_by=resolved_by,
            )
        finally:
            _emit_perf("repository.conflict.write", start=start, operation="force_local_over_cloud")


@dataclass
class RecordingCacheStatusAdapter(CacheStatusPort):
    invalidations: list[str] = field(default_factory=list)

    def invalidate(self, *, reason: str) -> None:
        text = str(reason or "")
        self.invalidations.append(text)
        _emit_perf(f"cache.invalidate.{_label_segment(text)}")


@dataclass
class RecordingMigrationAuditAdapter(MigrationAuditPort):
    records: list[dict[str, Any]] = field(default_factory=list)

    def record(
        self,
        *,
        category: str,
        message: str,
        diagnostics: Mapping[str, Any],
    ) -> None:
        self.records.append(
            {
                "category": str(category or ""),
                "message": str(message or ""),
                "diagnostics": dict(diagnostics),
            }
        )


def _conflict_dict(conflict: ConflictEntry) -> dict[str, Any]:
    return {
        "id": conflict.conflict_id,
        "entity_type": conflict.entity_type,
        "entity_key": conflict.entity_key,
        "field_key": conflict.field_key,
        "local_value": conflict.local_value,
        "remote_value": conflict.remote_value,
        "payload": dict(conflict.payload),
    }
