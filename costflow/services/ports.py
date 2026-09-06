"""Repository and use-case port contracts for cloud-migration prep."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class ProjectIdentity:
    project_uid: str
    project_number: str
    project_name: str
    explicit_parent_uid: str | None = None
    is_sub_row: bool = False


@dataclass(frozen=True)
class VendorIdentity:
    vendor_uid: str
    vendor_number: str
    vendor_name: str
    payee_name: str = ""
    scope_of_work: str = ""
    scope_cost_codes: str = ""


@dataclass(frozen=True)
class PermissionCheck:
    allowed: bool
    reason: str = ""


@dataclass(frozen=True)
class SyncStatusSnapshot:
    pending_count: int = 0
    dead_count: int = 0
    conflict_count: int = 0


@dataclass(frozen=True)
class ConflictEntry:
    conflict_id: int
    entity_type: str
    entity_key: str
    field_key: str = ""
    local_value: str = ""
    remote_value: str = ""
    payload: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AuditEvent:
    entity_type: str
    entity_key: str
    action: str
    field_key: str = ""
    old_value: str = ""
    new_value: str = ""
    source_window: str = ""
    actor_user_id: str = ""
    project_uid: str = ""
    project_name: str = ""
    payload: Mapping[str, Any] = field(default_factory=dict)


class ProjectReadPort(Protocol):
    def get_project(self, project_uid: str) -> ProjectIdentity | None: ...

    def list_projects(self) -> tuple[ProjectIdentity, ...]: ...


class VendorReadPort(Protocol):
    def get_vendor(self, vendor_uid: str) -> VendorIdentity | None: ...

    def list_vendors(self) -> tuple[VendorIdentity, ...]: ...


class SourceReadPort(Protocol):
    def source_record(self, source_key: str, record_key: str) -> Mapping[str, Any] | None: ...


class CostSummaryReadPort(Protocol):
    def project_profile_snapshot(self, project_uid: str) -> Mapping[str, Any] | None: ...


class PermissionReadPort(Protocol):
    def can_edit_business(self, *, actor_user_id: str, project_uid: str = "") -> PermissionCheck: ...


class SyncStatusReadPort(Protocol):
    def get_sync_status(self) -> SyncStatusSnapshot: ...


class ProjectMutationPort(Protocol):
    def rename_project(self, *, project_uid: str, project_name: str) -> ProjectIdentity: ...

    def set_project_number(self, *, project_uid: str, project_number: str) -> ProjectIdentity: ...

    def set_project_sub_row(self, *, project_uid: str, is_sub_row: bool) -> ProjectIdentity: ...


class VendorMutationPort(Protocol):
    def create_vendor(self, *, vendor_number: str = "", vendor_name: str = "") -> VendorIdentity: ...

    def rename_vendor(self, *, vendor_uid: str, vendor_name: str) -> VendorIdentity: ...

    def set_vendor_number(self, *, vendor_uid: str, vendor_number: str) -> VendorIdentity: ...

    def set_vendor_scope(self, *, vendor_uid: str, scope_of_work: str) -> VendorIdentity: ...

    def set_vendor_scope_codes(self, *, vendor_uid: str, scope_cost_codes: str) -> VendorIdentity: ...


class BusinessMutationPort(Protocol):
    def enqueue_sync(
        self,
        *,
        entity_type: str,
        entity_key: str,
        action: str,
        payload: Mapping[str, Any],
    ) -> None: ...

    def append_audit(self, event: AuditEvent) -> None: ...


class ConflictMutationPort(Protocol):
    def adopt_cloud(self, conflict: ConflictEntry, *, resolved_by: str) -> None: ...

    def force_local_over_cloud(self, conflict: ConflictEntry, *, resolved_by: str) -> bool: ...


class CacheStatusPort(Protocol):
    def invalidate(self, *, reason: str) -> None: ...


class MigrationAuditPort(Protocol):
    def record(
        self,
        *,
        category: str,
        message: str,
        diagnostics: Mapping[str, Any],
    ) -> None: ...
