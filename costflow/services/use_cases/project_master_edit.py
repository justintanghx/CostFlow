"""Project master edit use case."""

from __future__ import annotations

import time
from dataclasses import dataclass

from ...dynamic_cost import parse_in_dynamic_override
from ..ports import (
    AuditEvent,
    BusinessMutationPort,
    CacheStatusPort,
    PermissionReadPort,
    ProjectMutationPort,
    ProjectReadPort,
)
from .base import UseCaseResult

_HIDDEN_UID_FIELDS = {"project_uid", "hidden_project_uid", "project_hidden_uid"}


def _is_sub_row_value(value: object) -> bool:
    parsed = parse_in_dynamic_override(value)
    return parsed is True or str(value or "").strip() == "子行"


def _failure(
    message: str,
    reason_code: str,
    *,
    refresh_hint: str = "current_row_only",
    **reason_params: object,
) -> UseCaseResult:
    """Return a stable UI reason while retaining the legacy diagnostic message."""
    return UseCaseResult(
        False,
        message,
        False,
        refresh_hint,
        diagnostics={
            "reason_code": reason_code,
            "reason_params": dict(reason_params),
        },
    )


def _emit_perf(label: str, *, start: float, **fields: object) -> None:
    try:
        from .. import perf_log

        perf_log.emit(label, (time.perf_counter() - start) * 1000.0, **fields)
    except Exception:
        pass


@dataclass(frozen=True)
class ProjectMasterEditCommand:
    actor_user_id: str
    project_uid: str
    field_key: str
    old_value: str = ""
    new_value: str = ""
    source_window: str = "project_info"


class ProjectMasterEditUseCase:
    def __init__(
        self,
        *,
        projects: ProjectReadPort,
        mutations: ProjectMutationPort,
        permissions: PermissionReadPort,
        business: BusinessMutationPort,
        cache: CacheStatusPort,
    ):
        self.projects = projects
        self.mutations = mutations
        self.permissions = permissions
        self.business = business
        self.cache = cache

    def execute(self, command: ProjectMasterEditCommand) -> UseCaseResult:
        start = time.perf_counter()
        project_uid = str(command.project_uid or "").strip()
        field_key = str(command.field_key or "").strip()
        new_value = str(command.new_value or "").strip()
        old_value = str(command.old_value or "")
        try:
            if field_key in _HIDDEN_UID_FIELDS:
                return _failure(
                    "Project UID is hidden and cannot be edited.",
                    "project_hidden_uid",
                    refresh_hint="none",
                )
            current = self.projects.get_project(project_uid)
            if current is None:
                return _failure(
                    "Project master row no longer exists.",
                    "project_row_missing",
                )
            decision = self.permissions.can_edit_business(
                actor_user_id=str(command.actor_user_id or ""),
                project_uid=project_uid,
            )
            if not decision.allowed:
                return _failure(
                    decision.reason or "Permission denied.",
                    "permission_denied",
                )
            if field_key == "project_info_project_name":
                return self._rename(command, current.project_name, old_value, new_value)
            if field_key == "project_info_project_id":
                return self._set_number(command, current.project_name, current.project_number, old_value, new_value)
            if field_key == "project_info_is_sub_row":
                return self._set_sub_row(command, current.project_name, old_value, new_value)
            return _failure(
                f"Unsupported project master field: {field_key}",
                "project_unsupported_field",
                field_key=field_key,
            )
        finally:
            _emit_perf(
                "use_case.project_master_edit.total",
                start=start,
                field_key=field_key,
                project_uid=project_uid,
            )

    def _rename(
        self,
        command: ProjectMasterEditCommand,
        current_name: str,
        old_value: str,
        new_value: str,
    ) -> UseCaseResult:
        if new_value == str(current_name or ""):
            return UseCaseResult(True, "", False, "current_row_only")
        if any(
            item.project_uid != command.project_uid and item.project_name == new_value
            for item in self.projects.list_projects()
        ):
            return _failure(
                f"Project name {new_value} already exists.",
                "project_duplicate_name",
                value=new_value,
            )
        updated = self.mutations.rename_project(project_uid=command.project_uid, project_name=new_value)
        self.business.enqueue_sync(
            entity_type="project_master",
            entity_key=updated.project_uid,
            action="upsert",
            payload={"org_id": "local", "project_id": updated.project_uid},
        )
        self.business.append_audit(
            AuditEvent(
                entity_type="project_profile",
                entity_key=updated.project_uid,
                action="update",
                field_key=command.field_key,
                old_value=old_value,
                new_value=new_value,
                source_window=command.source_window,
                actor_user_id=command.actor_user_id,
                project_uid=updated.project_uid,
                project_name=updated.project_name,
                payload={"cache_invalidation_reason": "master.business_name"},
            )
        )
        self.cache.invalidate(reason="master.business_name")
        return UseCaseResult(
            True,
            "",
            True,
            "master_data_changed",
            diagnostics={
                "entity_uid": updated.project_uid,
                "sync_enqueued": True,
                "audit_logged": True,
                "cache_invalidation_reason": "master.business_name",
            },
        )

    def _set_number(
        self,
        command: ProjectMasterEditCommand,
        project_name: str,
        current_number: str,
        old_value: str,
        new_value: str,
    ) -> UseCaseResult:
        if new_value == current_number:
            return UseCaseResult(True, "", False, "current_row_only")
        if new_value and any(
            item.project_uid != command.project_uid and item.project_number == new_value
            for item in self.projects.list_projects()
        ):
            return _failure(
                f"Project number {new_value} already exists.",
                "project_duplicate_number",
                value=new_value,
            )
        updated = self.mutations.set_project_number(
            project_uid=command.project_uid,
            project_number=new_value,
        )
        self.business.enqueue_sync(
            entity_type="project_master",
            entity_key=updated.project_uid,
            action="upsert",
            payload={"org_id": "local", "project_id": updated.project_uid},
        )
        self.business.append_audit(
            AuditEvent(
                entity_type="project_profile",
                entity_key=updated.project_uid,
                action="update",
                field_key=command.field_key,
                old_value=old_value,
                new_value=new_value,
                source_window=command.source_window,
                actor_user_id=command.actor_user_id,
                project_uid=updated.project_uid,
                project_name=project_name,
                payload={"cache_invalidation_reason": "master.display_number"},
            )
        )
        self.cache.invalidate(reason="master.display_number")
        return UseCaseResult(
            True,
            "",
            True,
            "current_row_only",
            diagnostics={
                "entity_uid": updated.project_uid,
                "sync_enqueued": True,
                "audit_logged": True,
                "cache_invalidation_reason": "master.display_number",
            },
        )

    def _set_sub_row(
        self,
        command: ProjectMasterEditCommand,
        project_name: str,
        old_value: str,
        new_value: str,
    ) -> UseCaseResult:
        is_sub_row = _is_sub_row_value(new_value)
        old_is_sub_row = _is_sub_row_value(old_value)
        if is_sub_row == old_is_sub_row:
            return UseCaseResult(True, "", False, "current_row_only")
        updated = self.mutations.set_project_sub_row(
            project_uid=command.project_uid,
            is_sub_row=is_sub_row,
        )
        self.business.enqueue_sync(
            entity_type="project_master",
            entity_key=updated.project_uid,
            action="upsert",
            payload={"org_id": "local", "project_id": updated.project_uid},
        )
        self.business.append_audit(
            AuditEvent(
                entity_type="project_profile",
                entity_key=updated.project_uid,
                action="update",
                field_key=command.field_key,
                old_value=old_value,
                new_value=new_value,
                source_window=command.source_window,
                actor_user_id=command.actor_user_id,
                project_uid=updated.project_uid,
                project_name=project_name,
                payload={"cache_invalidation_reason": "master.relationship"},
            )
        )
        self.cache.invalidate(reason="master.relationship")
        return UseCaseResult(
            True,
            "",
            True,
            "master_data_changed",
            diagnostics={
                "entity_uid": updated.project_uid,
                "sync_enqueued": True,
                "audit_logged": True,
                "cache_invalidation_reason": "master.relationship",
            },
        )
