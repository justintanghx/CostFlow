"""Vendor master edit use case."""

from __future__ import annotations

import time
from dataclasses import dataclass

from ..ports import (
    AuditEvent,
    BusinessMutationPort,
    CacheStatusPort,
    PermissionReadPort,
    VendorMutationPort,
    VendorReadPort,
)
from .base import UseCaseResult

_HIDDEN_UID_FIELDS = {"vendor_uid", "hidden_vendor_uid", "vendor_hidden_uid"}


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
class VendorMasterEditCommand:
    actor_user_id: str
    vendor_uid: str
    vendor_number: str
    vendor_name: str
    field_key: str
    old_value: str = ""
    new_value: str = ""
    source_window: str = "supplier"


class VendorMasterEditUseCase:
    def __init__(
        self,
        *,
        vendors: VendorReadPort,
        mutations: VendorMutationPort,
        permissions: PermissionReadPort,
        business: BusinessMutationPort,
        cache: CacheStatusPort,
    ):
        self.vendors = vendors
        self.mutations = mutations
        self.permissions = permissions
        self.business = business
        self.cache = cache

    def execute(self, command: VendorMasterEditCommand) -> UseCaseResult:
        start = time.perf_counter()
        vendor_uid = str(command.vendor_uid or "").strip()
        field_key = str(command.field_key or "").strip()
        current_number = str(command.vendor_number or "").strip()
        new_value = str(command.new_value or "").strip()
        old_value = str(command.old_value or "")
        try:
            if field_key in _HIDDEN_UID_FIELDS:
                return _failure(
                    "Vendor UID is hidden and cannot be edited.",
                    "vendor_hidden_uid",
                    refresh_hint="none",
                )
            decision = self.permissions.can_edit_business(actor_user_id=str(command.actor_user_id or ""))
            if not decision.allowed:
                return _failure(
                    decision.reason or "Permission denied.",
                    "permission_denied",
                )
            if not vendor_uid and field_key in {"vendor_id", "supplier_name"}:
                return self._create_from_blank(command, current_number, new_value)
            if not vendor_uid:
                message = "Please fill Vendor ID first." if new_value else ""
                if message:
                    return _failure(message, "vendor_id_required")
                return UseCaseResult(True, "", False, "current_row_only")
            current = self.vendors.get_vendor(vendor_uid)
            if current is None:
                return _failure(
                    "Vendor master row no longer exists.",
                    "vendor_row_missing",
                )
            if field_key == "supplier_name":
                return self._rename(command, current.vendor_name, old_value, new_value)
            if field_key == "vendor_id":
                return self._set_number(command, current.vendor_name, current.vendor_number, old_value, new_value)
            if field_key in {"vendor_scope_of_work", "vendor_scope_cost_codes"}:
                return self._set_scope(command, current.vendor_name, old_value, new_value)
            return _failure(
                f"Unsupported vendor master field: {field_key}",
                "vendor_unsupported_field",
                field_key=field_key,
            )
        finally:
            _emit_perf(
                "use_case.vendor_master_edit.total",
                start=start,
                field_key=field_key,
                vendor_uid=vendor_uid,
            )

    def _create_from_blank(
        self,
        command: VendorMasterEditCommand,
        current_number: str,
        new_value: str,
    ) -> UseCaseResult:
        if command.field_key == "vendor_id":
            if not new_value:
                return UseCaseResult(True, "", False, "current_row_only")
            if any(item.vendor_number == new_value for item in self.vendors.list_vendors()):
                return _failure(
                    f"Vendor number {new_value} already exists.",
                    "vendor_duplicate_number",
                    value=new_value,
                )
            created = self.mutations.create_vendor(vendor_number=new_value, vendor_name="")
            return self._write_side_effects(
                command=command,
                vendor_uid=created.vendor_uid,
                vendor_name="",
                old_value=command.old_value,
                new_value=command.new_value,
                refresh_hint="master_data_changed",
                cache_reason="master.display_number",
            )
        if not new_value:
            return UseCaseResult(True, "", False, "current_row_only")
        if any(item.vendor_name == new_value for item in self.vendors.list_vendors()):
            return _failure(
                f"Vendor name {new_value} already exists.",
                "vendor_duplicate_name",
                value=new_value,
            )
        created = self.mutations.create_vendor(vendor_number=current_number, vendor_name=new_value)
        return self._write_side_effects(
            command=command,
            vendor_uid=created.vendor_uid,
            vendor_name=created.vendor_name,
            old_value=command.old_value,
            new_value=command.new_value,
            refresh_hint="master_data_changed",
            cache_reason="master.business_name",
        )

    def _rename(
        self,
        command: VendorMasterEditCommand,
        current_name: str,
        old_value: str,
        new_value: str,
    ) -> UseCaseResult:
        if new_value == current_name:
            return UseCaseResult(True, "", False, "current_row_only")
        if any(
            item.vendor_uid != command.vendor_uid and item.vendor_name == new_value
            for item in self.vendors.list_vendors()
        ):
            return _failure(
                f"Vendor name {new_value} already exists.",
                "vendor_duplicate_name",
                value=new_value,
            )
        self.mutations.rename_vendor(vendor_uid=command.vendor_uid, vendor_name=new_value)
        return self._write_side_effects(
            command=command,
            vendor_uid=command.vendor_uid,
            vendor_name=new_value,
            old_value=old_value,
            new_value=new_value,
            refresh_hint="master_data_changed",
            cache_reason="master.business_name",
        )

    def _set_number(
        self,
        command: VendorMasterEditCommand,
        vendor_name: str,
        current_number: str,
        old_value: str,
        new_value: str,
    ) -> UseCaseResult:
        if new_value == current_number:
            return UseCaseResult(True, "", False, "current_row_only")
        if new_value and any(
            item.vendor_uid != command.vendor_uid and item.vendor_number == new_value
            for item in self.vendors.list_vendors()
        ):
            return _failure(
                f"Vendor number {new_value} already exists.",
                "vendor_duplicate_number",
                value=new_value,
            )
        self.mutations.set_vendor_number(vendor_uid=command.vendor_uid, vendor_number=new_value)
        return self._write_side_effects(
            command=command,
            vendor_uid=command.vendor_uid,
            vendor_name=vendor_name,
            old_value=old_value,
            new_value=new_value,
            refresh_hint="current_row_only",
            cache_reason="master.display_number",
        )

    def _set_scope(
        self,
        command: VendorMasterEditCommand,
        vendor_name: str,
        old_value: str,
        new_value: str,
    ) -> UseCaseResult:
        if new_value == old_value:
            return UseCaseResult(True, "", False, "current_row_only")
        if command.field_key == "vendor_scope_cost_codes":
            self.mutations.set_vendor_scope_codes(vendor_uid=command.vendor_uid, scope_cost_codes=new_value)
        else:
            self.mutations.set_vendor_scope(vendor_uid=command.vendor_uid, scope_of_work=new_value)
        return self._write_side_effects(
            command=command,
            vendor_uid=command.vendor_uid,
            vendor_name=vendor_name,
            old_value=old_value,
            new_value=new_value,
            refresh_hint="master_data_changed",
            cache_reason="master.scope",
        )

    def _write_side_effects(
        self,
        *,
        command: VendorMasterEditCommand,
        vendor_uid: str,
        vendor_name: str,
        old_value: str,
        new_value: str,
        refresh_hint: str,
        cache_reason: str,
    ) -> UseCaseResult:
        self.business.enqueue_sync(
            entity_type="vendor_master",
            entity_key=vendor_uid,
            action="upsert",
            payload={"org_id": "local", "vendor_id": vendor_uid},
        )
        self.business.append_audit(
            AuditEvent(
                entity_type="vendor",
                entity_key=vendor_uid,
                action="update",
                field_key=command.field_key,
                old_value=old_value,
                new_value=new_value,
                source_window=command.source_window,
                actor_user_id=command.actor_user_id,
                project_name=vendor_name,
                payload={"cache_invalidation_reason": cache_reason},
            )
        )
        self.cache.invalidate(reason=cache_reason)
        return UseCaseResult(
            True,
            "",
            True,
            refresh_hint,
            diagnostics={
                "entity_uid": vendor_uid,
                "sync_enqueued": True,
                "audit_logged": True,
                "cache_invalidation_reason": cache_reason,
            },
        )
