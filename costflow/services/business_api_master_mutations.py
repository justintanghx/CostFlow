"""Desktop adapters for business-api-backed master-data mutations."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from costflow.schema import off_process_stable_id

from .business_api_client import BusinessApiUnavailable, build_business_api_client_from_cloud
from .ports import AuditEvent, PermissionCheck, ProjectIdentity, VendorIdentity

_SUB_ROW_LABEL = "\u5b50\u884c"
_PENDING_COST_OVERRIDE_FIELD = "override_pending_cost"
_PENDING_COST_NOTE_FIELD = "override_pending_cost_note"
_PROJECT_INFO_VIEW = "project_info"
_COST_SUMMARY_VIEW = "cost_summary"


@dataclass
class NoopBusinessMutationAdapter:
    """Suppress legacy local sync/audit side effects in API-authoritative mode."""

    def enqueue_sync(
        self,
        *,
        entity_type: str,
        entity_key: str,
        action: str,
        payload: Mapping[str, Any],
    ) -> None:
        del entity_type, entity_key, action, payload

    def append_audit(self, event: AuditEvent) -> None:
        del event


class BusinessApiPermissionReadAdapter:
    """Fail-closed permission port backed by a prevalidated UI snapshot."""

    def __init__(
        self,
        resolve: Callable[[str], PermissionCheck] | None = None,
    ) -> None:
        self._resolve = resolve

    def can_edit_business(
        self,
        *,
        actor_user_id: str,
        project_uid: str = "",
    ) -> PermissionCheck:
        del actor_user_id
        if self._resolve is None:
            return PermissionCheck(
                allowed=False,
                reason="validated online permission snapshot is unavailable",
            )
        decision = self._resolve(str(project_uid or "").strip())
        return PermissionCheck(bool(decision.allowed), str(decision.reason or ""))


class BusinessApiProjectRepositoryAdapter:
    def __init__(self, db, cloud) -> None:
        self._db = db
        self._cloud = cloud
        self._cached_rows: list[dict[str, Any]] | None = None

    def get_project(self, project_uid: str) -> ProjectIdentity | None:
        row = self._row(project_uid)
        return _project_identity(row) if row is not None else None

    def list_projects(self) -> tuple[ProjectIdentity, ...]:
        return tuple(_project_identity(row) for row in self._rows())

    def rename_project(self, *, project_uid: str, project_name: str) -> ProjectIdentity:
        row = self._require_row(project_uid)
        base_revision = _revision(row)
        self._client().commit_mutation(
            {
                "operation": "upsert",
                "entity_type": "project_master",
                "entity_id": project_uid,
                "base_revision": base_revision,
                "payload": {
                    "field_key": "project_info_project_name",
                    "new_value": str(project_name or "").strip(),
                    "source_window": "project_info",
                },
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        return self._authoritative_project(project_uid)

    def set_project_number(self, *, project_uid: str, project_number: str) -> ProjectIdentity:
        row = self._require_row(project_uid)
        base_revision = _revision(row)
        self._client().commit_mutation(
            {
                "operation": "upsert",
                "entity_type": "project_master",
                "entity_id": project_uid,
                "base_revision": base_revision,
                "payload": {
                    "field_key": "project_info_project_id",
                    "new_value": str(project_number or "").strip(),
                    "source_window": "project_info",
                },
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        return self._authoritative_project(project_uid)

    def set_project_sub_row(self, *, project_uid: str, is_sub_row: bool) -> ProjectIdentity:
        row = self._require_row(project_uid)
        base_revision = _revision(row)
        self._client().commit_mutation(
            {
                "operation": "upsert",
                "entity_type": "project_master",
                "entity_id": project_uid,
                "base_revision": base_revision,
                "payload": {
                    "field_key": "project_info_is_sub_row",
                    "new_value": _SUB_ROW_LABEL if is_sub_row else "",
                    "source_window": "project_info",
                },
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        return self._authoritative_project(project_uid)

    def create_project(
        self,
        *,
        project_name: str,
        project_number: str = "",
        project_uid: str = "",
    ) -> ProjectIdentity:
        """Create a project with an opaque UID and display-only project number.

        ``project_uid`` remains an optional compatibility seam for typed internal
        callers. User-entered project numbers are never promoted to identity.
        """

        project_uid = str(project_uid or "").strip() or f"project-{uuid.uuid4().hex}"
        project_number = str(project_number or "").strip()
        self._client().commit_mutation(
            {
                "operation": "upsert",
                "entity_type": "project_master",
                "entity_id": project_uid,
                "base_revision": 0,
                "payload": {
                    "project_id": project_uid,
                    "project_number": project_number,
                    "field_key": "project_info_project_name",
                    "new_value": str(project_name or "").strip(),
                    "source_window": "project_info",
                },
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        return self._authoritative_project(project_uid)

    def delete_project(self, *, project_uid: str) -> None:
        row = self._require_row(project_uid)
        self._client().commit_mutation(
            {
                "operation": "delete",
                "entity_type": "project_master",
                "entity_id": project_uid,
                "base_revision": _revision(row),
                "payload": {"project_id": project_uid, "source_window": "project_info"},
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        self._cached_rows = None
        if self._row(project_uid) is not None:
            raise ValueError(f"Cloud project delete was not authoritative: {project_uid}")

    def _authoritative_project(self, project_uid: str) -> ProjectIdentity:
        self._cached_rows = None
        return _project_identity(self._require_row(project_uid))

    def _client(self):
        client = build_business_api_client_from_cloud(self._db, self._cloud)
        if not client.is_available():
            raise BusinessApiUnavailable(
                "business api is unavailable; this edit requires online cloud authority"
            )
        return client

    def _rows(self) -> list[dict[str, Any]]:
        if self._cached_rows is None:
            envelope = self._client().read_projects()
            payload = envelope.get("payload")
            self._cached_rows = (
                [row for row in payload if isinstance(row, dict)]
                if isinstance(payload, list)
                else []
            )
        return list(self._cached_rows)

    def _row(self, project_uid: str) -> dict[str, Any] | None:
        project_uid = str(project_uid or "").strip()
        return next(
            (
                row
                for row in self._rows()
                if str(row.get("project_uid") or row.get("project_id") or "").strip() == project_uid
            ),
            None,
        )

    def _require_row(self, project_uid: str) -> dict[str, Any]:
        row = self._row(project_uid)
        if row is None:
            raise ValueError(f"Unknown project_uid: {project_uid}")
        return row

class BusinessApiVendorRepositoryAdapter:
    def __init__(self, db, cloud) -> None:
        self._db = db
        self._cloud = cloud
        self._cached_rows: list[dict[str, Any]] | None = None

    def get_vendor(self, vendor_uid: str) -> VendorIdentity | None:
        row = self._row(vendor_uid)
        return _vendor_identity(row) if row is not None else None

    def list_vendors(self) -> tuple[VendorIdentity, ...]:
        return tuple(_vendor_identity(row) for row in self._rows())

    def create_vendor(self, *, vendor_number: str = "", vendor_name: str = "") -> VendorIdentity:
        clean_number = str(vendor_number or "").strip()
        clean_name = str(vendor_name or "").strip()
        vendor_uid = f"vendor-{uuid.uuid4().hex}"
        field_key = "vendor_id" if clean_number else "supplier_name"
        new_value = clean_number if clean_number else clean_name
        self._client().commit_mutation(
            {
                "operation": "upsert",
                "entity_type": "vendor_master",
                "entity_id": vendor_uid,
                "base_revision": 0,
                "payload": {
                    "field_key": field_key,
                    "new_value": new_value,
                    "vendor_number": clean_number,
                    "source_window": "supplier",
                },
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        return self._authoritative_vendor(vendor_uid)

    def rename_vendor(self, *, vendor_uid: str, vendor_name: str) -> VendorIdentity:
        row = self._require_row(vendor_uid)
        base_revision = _revision(row)
        self._client().commit_mutation(
            {
                "operation": "upsert",
                "entity_type": "vendor_master",
                "entity_id": vendor_uid,
                "base_revision": base_revision,
                "payload": {
                    "field_key": "supplier_name",
                    "new_value": str(vendor_name or "").strip(),
                    "source_window": "supplier",
                },
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        return self._authoritative_vendor(vendor_uid)

    def set_vendor_number(self, *, vendor_uid: str, vendor_number: str) -> VendorIdentity:
        row = self._require_row(vendor_uid)
        base_revision = _revision(row)
        self._client().commit_mutation(
            {
                "operation": "upsert",
                "entity_type": "vendor_master",
                "entity_id": vendor_uid,
                "base_revision": base_revision,
                "payload": {
                    "field_key": "vendor_id",
                    "new_value": str(vendor_number or "").strip(),
                    "source_window": "supplier",
                },
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        return self._authoritative_vendor(vendor_uid)

    def set_vendor_scope(self, *, vendor_uid: str, scope_of_work: str) -> VendorIdentity:
        row = self._require_row(vendor_uid)
        base_revision = _revision(row)
        self._client().commit_mutation(
            {
                "operation": "upsert",
                "entity_type": "vendor_master",
                "entity_id": vendor_uid,
                "base_revision": base_revision,
                "payload": {
                    "field_key": "vendor_scope_of_work",
                    "new_value": str(scope_of_work or "").strip(),
                    "source_window": "supplier",
                },
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        return self._authoritative_vendor(vendor_uid)

    def delete_vendor(self, *, vendor_uid: str) -> None:
        row = self._require_row(vendor_uid)
        self._client().commit_mutation(
            {
                "operation": "delete",
                "entity_type": "vendor_master",
                "entity_id": vendor_uid,
                "base_revision": _revision(row),
                "payload": {"vendor_id": vendor_uid, "source_window": "supplier"},
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        self._cached_rows = None
        if self._row(vendor_uid) is not None:
            raise ValueError(f"Cloud vendor delete was not authoritative: {vendor_uid}")

    def _authoritative_vendor(self, vendor_uid: str) -> VendorIdentity:
        self._cached_rows = None
        return _vendor_identity(self._require_row(vendor_uid))

    def _client(self):
        client = build_business_api_client_from_cloud(self._db, self._cloud)
        if not client.is_available():
            raise BusinessApiUnavailable(
                "business api is unavailable; this edit requires online cloud authority"
            )
        return client

    def _rows(self) -> list[dict[str, Any]]:
        if self._cached_rows is None:
            envelope = self._client().read_vendors()
            payload = envelope.get("payload")
            self._cached_rows = (
                [row for row in payload if isinstance(row, dict)]
                if isinstance(payload, list)
                else []
            )
        return list(self._cached_rows)

    def _row(self, vendor_uid: str) -> dict[str, Any] | None:
        vendor_uid = str(vendor_uid or "").strip()
        return next(
            (
                row
                for row in self._rows()
                if str(row.get("vendor_uid") or row.get("vendor_id") or "").strip() == vendor_uid
            ),
            None,
        )

    def _require_row(self, vendor_uid: str) -> dict[str, Any]:
        row = self._row(vendor_uid)
        if row is None:
            raise ValueError(f"Unknown vendor_uid: {vendor_uid}")
        return row

class BusinessApiProjectProfileMutationAdapter:
    def __init__(self, db, cloud) -> None:
        self._db = db
        self._cloud = cloud

    def update_field(
        self,
        *,
        project_uid: str,
        field_key: str,
        value: Any,
        source_window: str = "project_info",
    ) -> None:
        project_uid = str(project_uid or "").strip()
        field_key = str(field_key or "").strip()
        if not project_uid:
            raise ValueError("project_uid is required")
        if not field_key:
            raise ValueError("field_key is required")
        base_revision = self._project_profile_revision(project_uid)
        self._client().commit_mutation(
            {
                "operation": "upsert",
                "entity_type": "project_profile",
                "entity_id": project_uid,
                "base_revision": base_revision,
                "payload": {
                    "field_key": field_key,
                    "new_value": value,
                    "source_window": str(source_window or "project_info"),
                },
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        try:
            from .business_api_read_models import invalidate_all_read_model_caches

            invalidate_all_read_model_caches(self._db)
        except Exception as exc:
            print(f"business api project-profile cache invalidate warning: {exc}")

    def _client(self):
        client = build_business_api_client_from_cloud(self._db, self._cloud)
        if not client.is_available():
            raise BusinessApiUnavailable(
                "business api is unavailable; this edit requires online cloud authority"
            )
        return client

    def _project_profile_revision(self, project_uid: str) -> int:
        envelope = self._client().read_project_info()
        payload = envelope.get("payload") if isinstance(envelope, dict) else None
        if not isinstance(payload, dict):
            raise ValueError("business api project_info payload is unavailable")
        rows = payload.get("rows")
        if not isinstance(rows, list) or not any(
            str(row.get("row_key") or "").strip() == project_uid
            for row in rows
            if isinstance(row, dict)
        ):
            raise ValueError(f"Unknown project_uid: {project_uid}")
        entity_revisions = payload.get("entity_revisions")
        if not isinstance(entity_revisions, dict):
            return 0
        try:
            return int(entity_revisions.get(project_uid) or 0)
        except Exception:
            return 0


class BusinessApiProjectCostOverrideMutationAdapter:
    def __init__(self, db, cloud) -> None:
        self._db = db
        self._cloud = cloud

    def set_pending_cost_override(
        self,
        *,
        project_uid: str,
        value: Any,
        default_value_at_edit: Any,
        note: str = "",
        source_window: str = "cost_summary",
    ) -> None:
        self._commit_override(
            project_uid=project_uid,
            field_key=_PENDING_COST_OVERRIDE_FIELD,
            value=value,
            default_value_at_edit=default_value_at_edit,
            reason=note,
            source_window=source_window,
        )

    def set_pending_cost_note(
        self,
        *,
        project_uid: str,
        note: str,
        source_window: str = "cost_summary",
    ) -> None:
        self._commit_override(
            project_uid=project_uid,
            field_key=_PENDING_COST_NOTE_FIELD,
            value=note,
            default_value_at_edit="",
            reason=note,
            source_window=source_window,
        )

    def _commit_override(
        self,
        *,
        project_uid: str,
        field_key: str,
        value: Any,
        default_value_at_edit: Any,
        reason: Any,
        source_window: str,
    ) -> None:
        project_uid = str(project_uid or "").strip()
        field_key = str(field_key or "").strip()
        if not project_uid:
            raise ValueError("project_uid is required")
        if not field_key:
            raise ValueError("field_key is required")
        entity_id = f"{project_uid}:{field_key}"
        base_revision = self._override_revision(project_uid, entity_id)
        self._client().commit_mutation(
            {
                "operation": "upsert",
                "entity_type": "project_cost_override",
                "entity_id": entity_id,
                "base_revision": base_revision,
                "payload": {
                    "project_id": project_uid,
                    "field_key": field_key,
                    "new_value": value,
                    "default_value_at_edit": default_value_at_edit,
                    "reason": reason,
                    "source_window": str(source_window or "cost_summary"),
                },
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        try:
            from .business_api_read_models import invalidate_all_read_model_caches

            invalidate_all_read_model_caches(self._db)
        except Exception as exc:
            print(f"business api project-cost-override cache invalidate warning: {exc}")

    def _client(self):
        client = build_business_api_client_from_cloud(self._db, self._cloud)
        if not client.is_available():
            raise BusinessApiUnavailable(
                "business api is unavailable; this edit requires online cloud authority"
            )
        return client

    def _override_revision(self, project_uid: str, entity_id: str) -> int:
        envelope = self._client().read_cost_summary(project_ids=(project_uid,))
        payload = envelope.get("payload") if isinstance(envelope, dict) else None
        if not isinstance(payload, dict):
            raise ValueError("business api cost_summary payload is unavailable")
        rows = payload.get("rows")
        if not isinstance(rows, list) or not any(
            str(
                (row.get("values") or {}).get("summary_project_id") or row.get("row_key") or ""
            ).strip()
            == project_uid
            for row in rows
            if isinstance(row, dict)
        ):
            raise ValueError(f"Unknown project_uid: {project_uid}")
        entity_revisions = payload.get("entity_revisions")
        if not isinstance(entity_revisions, dict):
            return 0
        try:
            return int(entity_revisions.get(entity_id) or 0)
        except Exception:
            return 0


class BusinessApiContractRowOverrideMutationAdapter:
    def __init__(self, db, cloud) -> None:
        self._db = db
        self._cloud = cloud

    def save_override(
        self,
        *,
        row_id: str,
        project_uid: str,
        contract_ids: list[str],
        source_window: str = "flow",
    ) -> None:
        clean_row_id = str(row_id or "").strip()
        clean_project_uid = str(project_uid or "").strip()
        clean_contract_ids = [str(item).strip() for item in contract_ids if str(item).strip()]
        if not clean_row_id:
            raise ValueError("row_id is required")
        if not clean_project_uid:
            raise ValueError("project_uid is required")
        base_revision = self._override_revision(clean_row_id)
        self._client().commit_mutation(
            {
                "operation": "upsert",
                "entity_type": "contract_row_override",
                "entity_id": clean_row_id,
                "base_revision": base_revision,
                "payload": {
                    "row_id": clean_row_id,
                    "project_id": clean_project_uid,
                    "contract_ids": clean_contract_ids,
                    "source_window": str(source_window or "flow"),
                },
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        try:
            from .business_api_read_models import invalidate_all_read_model_caches

            invalidate_all_read_model_caches(self._db)
        except Exception as exc:
            print(f"business api contract-row-override cache invalidate warning: {exc}")

    def _client(self):
        client = build_business_api_client_from_cloud(self._db, self._cloud)
        if not client.is_available():
            raise BusinessApiUnavailable(
                "business api is unavailable; this edit requires online cloud authority"
            )
        return client

    def _override_revision(self, row_id: str) -> int:
        try:
            row = self._db.fetchone(
                "SELECT revision FROM business_revisions WHERE entity_key=?",
                (f"contract_row_override:{str(row_id or '').strip()}",),
            )
        except Exception:
            return 0
        if row is None:
            return 0
        try:
            return int(row["revision"] or 0)
        except Exception:
            return 0


class BusinessApiProjectBudgetVersionMutationAdapter:
    def __init__(self, db, cloud) -> None:
        self._db = db
        self.db = db
        self._cloud = cloud
        self.api_authoritative = True

    def import_version(
        self,
        *,
        project_uid: str,
        version: Mapping[str, Any],
        source_window: str = "project_budget_import",
    ) -> str:
        clean_project_uid = str(project_uid or "").strip()
        if not clean_project_uid:
            raise ValueError("project_uid is required")
        payload_version = dict(version or {})
        version_id = str(payload_version.get("version_id") or "").strip()
        if not version_id:
            raise ValueError("version_id is required")
        payload = {
            "project_id": clean_project_uid,
            "version": payload_version,
            "source_window": str(source_window or "project_budget_import").strip()
            or "project_budget_import",
        }
        self._client(action="this import").commit_mutation(
            {
                "operation": "upsert",
                "entity_type": "project_budget_version",
                "entity_id": clean_project_uid,
                "base_revision": self._project_revision(clean_project_uid),
                "payload": payload,
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        self._invalidate_caches()
        return version_id

    def set_current_version(
        self,
        *,
        project_uid: str,
        version_id: str,
        source_window: str = "project_budget_history",
    ) -> None:
        clean_project_uid = str(project_uid or "").strip()
        clean_version_id = str(version_id or "").strip()
        if not clean_project_uid:
            raise ValueError("project_uid is required")
        if not clean_version_id:
            raise ValueError("version_id is required")
        payload = {
            "project_id": clean_project_uid,
            "version_id": clean_version_id,
            "source_window": str(source_window or "project_budget_history").strip()
            or "project_budget_history",
        }
        self._client(action="setting the current budget version").commit_mutation(
            {
                "operation": "set_current",
                "entity_type": "project_budget_version",
                "entity_id": clean_project_uid,
                "base_revision": self._project_revision(clean_project_uid),
                "payload": payload,
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        self._invalidate_caches()

    def update_current(
        self,
        org_id: str,
        project_uid: str,
        snapshot: Mapping[str, Any],
        recognized: Mapping[str, Any],
        column_label_map: Mapping[str, Any],
        summary_row_index: int,
        summary_row_manual: bool,
        budget_amount: Any,
        header_row_number: int | None = None,
        source_window: str = "project_budget_sheet",
    ) -> None:
        del org_id
        clean_project_uid = str(project_uid or "").strip()
        if not clean_project_uid:
            raise ValueError("project_uid is required")
        payload: dict[str, Any] = {
            "project_id": clean_project_uid,
            "snapshot": dict(snapshot or {}),
            "recognized": dict(recognized or {}),
            "column_label_map": dict(column_label_map or {}),
            "summary_row_index": int(summary_row_index),
            "summary_row_manual": bool(summary_row_manual),
            "budget_amount": budget_amount,
            "source_window": str(source_window or "project_budget_sheet").strip()
            or "project_budget_sheet",
        }
        if header_row_number is not None:
            payload["header_row_number"] = int(header_row_number)
        self._client(action="saving the current budget sheet").commit_mutation(
            {
                "operation": "update_current",
                "entity_type": "project_budget_version",
                "entity_id": clean_project_uid,
                "base_revision": self._project_revision(clean_project_uid),
                "payload": payload,
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        self._invalidate_caches()

    def soft_delete_tab(
        self,
        *,
        project_uid: str,
        source_window: str = "project_budget_tab_menu",
    ) -> None:
        clean_project_uid = str(project_uid or "").strip()
        if not clean_project_uid:
            raise ValueError("project_uid is required")
        payload = {
            "project_id": clean_project_uid,
            "source_window": str(source_window or "project_budget_tab_menu").strip()
            or "project_budget_tab_menu",
        }
        self._client(action="soft-deleting the budget tab").commit_mutation(
            {
                "operation": "soft_delete",
                "entity_type": "project_budget_version",
                "entity_id": clean_project_uid,
                "base_revision": self._project_revision(clean_project_uid),
                "payload": payload,
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        self._invalidate_caches()

    def restore_tab(
        self,
        *,
        project_uid: str,
        source_window: str = "project_budget_restore",
    ) -> None:
        clean_project_uid = str(project_uid or "").strip()
        if not clean_project_uid:
            raise ValueError("project_uid is required")
        payload = {
            "project_id": clean_project_uid,
            "source_window": str(source_window or "project_budget_restore").strip()
            or "project_budget_restore",
        }
        self._client(action="restoring the deleted budget tab").commit_mutation(
            {
                "operation": "restore",
                "entity_type": "project_budget_version",
                "entity_id": clean_project_uid,
                "base_revision": self._project_revision(clean_project_uid),
                "payload": payload,
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        self._invalidate_caches()

    def hard_delete_tab(
        self,
        *,
        project_uid: str,
        source_window: str = "project_budget_tab_menu",
    ) -> None:
        clean_project_uid = str(project_uid or "").strip()
        if not clean_project_uid:
            raise ValueError("project_uid is required")
        payload = {
            "project_id": clean_project_uid,
            "source_window": str(source_window or "project_budget_tab_menu").strip()
            or "project_budget_tab_menu",
        }
        self._client(action="hard-deleting the budget tab").commit_mutation(
            {
                "operation": "hard_delete",
                "entity_type": "project_budget_version",
                "entity_id": clean_project_uid,
                "base_revision": self._project_revision(clean_project_uid),
                "payload": payload,
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        self._invalidate_caches()

    def rename_tab(
        self,
        *,
        project_uid: str,
        new_project_uid: str,
        new_alias: str = "",
        source_window: str = "project_budget_tab_menu",
    ) -> None:
        clean_project_uid = str(project_uid or "").strip()
        clean_new_project_uid = str(new_project_uid or "").strip()
        if not clean_project_uid:
            raise ValueError("project_uid is required")
        if not clean_new_project_uid:
            raise ValueError("new_project_uid is required")
        if clean_project_uid == clean_new_project_uid:
            raise ValueError("new_project_uid must differ from project_uid")
        payload = {
            "project_id": clean_project_uid,
            "new_project_id": clean_new_project_uid,
            "new_alias": str(new_alias or "").strip(),
            "source_window": str(source_window or "project_budget_tab_menu").strip()
            or "project_budget_tab_menu",
        }
        self._client(action="moving the budget tab to another project").commit_mutation(
            {
                "operation": "rename",
                "entity_type": "project_budget_version",
                "entity_id": clean_project_uid,
                "base_revision": self._project_revision(clean_project_uid),
                "guard_revisions": {
                    f"project_budget_version:{clean_new_project_uid}": self._project_revision(
                        clean_new_project_uid
                    )
                },
                "payload": payload,
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        self._invalidate_caches()

    def _client(self, *, action: str):
        client = build_business_api_client_from_cloud(self._db, self._cloud)
        if not client.is_available():
            raise BusinessApiUnavailable(
                f"business api is unavailable; {action} requires online cloud authority"
            )
        return client

    def _project_revision(self, project_uid: str) -> int:
        try:
            row = self._db.fetchone(
                "SELECT revision FROM business_revisions WHERE entity_key=?",
                (f"project_budget_version:{str(project_uid or '').strip()}",),
            )
        except Exception:
            return 0
        if row is None:
            return 0
        try:
            return int(row["revision"] or 0)
        except Exception:
            return 0

    def _invalidate_caches(self) -> None:
        try:
            from .business_api_read_models import invalidate_all_read_model_caches

            invalidate_all_read_model_caches(self._db)
        except Exception as exc:
            print(f"business api project-budget cache invalidate warning: {exc}")


class BusinessApiOffProcessCostMutationAdapter:
    def __init__(self, db, cloud) -> None:
        self._db = db
        self._cloud = cloud

    def save_row(
        self,
        *,
        row_id: str,
        fields: Mapping[str, Any],
        source_window: str = "off_process_cost",
    ) -> str:
        payload = self._payload(row_id=row_id, fields=fields, source_window=source_window)
        entity_id = str(payload["row_id"] or "").strip()
        if not entity_id:
            raise ValueError("row_id is required")
        base_revision = self._row_revision(entity_id)
        self._client().commit_mutation(
            {
                "operation": "upsert",
                "entity_type": "off_process_cost",
                "entity_id": entity_id,
                "base_revision": base_revision,
                "payload": payload,
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        self._invalidate_caches()
        return entity_id

    def soft_delete_row(self, *, row_id: str, source_window: str = "off_process_cost") -> None:
        clean_row_id = str(row_id or "").strip()
        if not clean_row_id:
            raise ValueError("row_id is required")
        current = self._current_row(clean_row_id)
        payload = {
            "row_id": clean_row_id,
            "project_id": str(current.get("project_id") or "").strip() if current else "",
            "is_deleted": True,
            "source_window": str(source_window or "off_process_cost").strip() or "off_process_cost",
        }
        base_revision = self._row_revision(clean_row_id)
        self._client().commit_mutation(
            {
                "operation": "upsert",
                "entity_type": "off_process_cost",
                "entity_id": clean_row_id,
                "base_revision": base_revision,
                "payload": payload,
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        self._invalidate_caches()

    def _payload(
        self,
        *,
        row_id: str,
        fields: Mapping[str, Any],
        source_window: str,
    ) -> dict[str, Any]:
        clean_fields = {
            "project_id": str(fields.get("project_id") or "").strip(),
            "project_name": str(fields.get("project_name") or "").strip(),
            "cost_code": str(fields.get("cost_code") or "").strip(),
            "amount": str(fields.get("amount") or "").strip(),
            "cost_item": str(fields.get("cost_item") or "").strip(),
            "cost_desc": str(fields.get("cost_desc") or "").strip(),
            "vendor_id": str(fields.get("vendor_id") or "").strip(),
            "payee": str(fields.get("payee") or "").strip(),
            "pay_date": str(fields.get("pay_date") or "").strip(),
            "include_in_dynamic": str(fields.get("include_in_dynamic") or "").strip(),
        }
        clean_row_id = str(row_id or "").strip() or off_process_stable_id(
            clean_fields["project_id"],
            clean_fields["cost_code"],
            clean_fields["amount"],
            clean_fields["pay_date"],
            clean_fields["payee"],
            clean_fields["cost_item"],
            clean_fields["cost_desc"],
        )
        if not clean_row_id:
            clean_row_id = uuid.uuid4().hex
        return {
            "row_id": clean_row_id,
            **clean_fields,
            "source_window": str(source_window or "off_process_cost").strip() or "off_process_cost",
        }

    def _current_row(self, row_id: str) -> dict[str, Any] | None:
        envelope = self._client().read_off_process_costs()
        payload = envelope.get("payload") if isinstance(envelope, dict) else None
        rows = payload.get("rows") if isinstance(payload, dict) else None
        clean_row_id = str(row_id or "").strip()
        return next(
            (
                dict(row)
                for row in (rows or ())
                if isinstance(row, Mapping) and str(row.get("id") or "").strip() == clean_row_id
            ),
            None,
        )

    def current_row(self, row_id: str) -> dict[str, Any] | None:
        """Return the current cloud row; never consult shared SQLite."""
        return self._current_row(row_id)

    def _client(self):
        client = build_business_api_client_from_cloud(self._db, self._cloud)
        if not client.is_available():
            raise BusinessApiUnavailable(
                "business api is unavailable; this edit requires online cloud authority"
            )
        return client

    def _row_revision(self, row_id: str) -> int:
        row = self._current_row(row_id)
        if row is None:
            return 0
        try:
            return int(row.get("revision") or 0)
        except Exception:
            return 0

    def _invalidate_caches(self) -> None:
        try:
            from .business_api_read_models import invalidate_all_read_model_caches

            invalidate_all_read_model_caches(self._db)
        except Exception as exc:
            print(f"business api off-process cache invalidate warning: {exc}")


class BusinessApiOffProcessPaymentMutationAdapter:
    """Cloud-only typed mutations for child payments of one off-process cost."""

    def __init__(self, db, cloud) -> None:
        self._db = db
        self._cloud = cloud

    def save_payment(self, *, off_process_cost_id: str, payment: Mapping[str, Any]) -> None:
        from costflow.services.off_process_cost import payment_id_for

        idempotency_key = str(
            payment.get("idempotency_key") or payment.get("payment_id") or uuid.uuid4().hex
        ).strip()
        payment_id = str(payment.get("payment_id") or "").strip() or payment_id_for(
            off_process_cost_id,
            idempotency_key,
        )
        self._client().commit_mutation(
            {
                "operation": "upsert",
                "entity_type": "off_process_payment",
                "entity_id": payment_id,
                "base_revision": int(payment.get("revision") or 0),
                "payload": {
                    "off_process_cost_id": str(off_process_cost_id or "").strip(),
                    "amount": str(payment.get("amount") or "").strip(),
                    "paid_at": str(payment.get("paid_at") or "").strip(),
                    "payee": str(payment.get("payee") or "").strip(),
                    "source_link": str(payment.get("source_link") or "").strip(),
                    "idempotency_key": idempotency_key,
                    "source_window": "off_process_payment_dialog",
                },
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        self._invalidate_caches()

    def delete_payment(self, payment: Mapping[str, Any]) -> None:
        payment_id = str(payment.get("payment_id") or "").strip()
        if not payment_id:
            return
        self._client().commit_mutation(
            {
                "operation": "delete",
                "entity_type": "off_process_payment",
                "entity_id": payment_id,
                "base_revision": int(payment.get("revision") or 0),
                "payload": {"source_window": "off_process_payment_dialog"},
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        self._invalidate_caches()

    def _client(self):
        client = build_business_api_client_from_cloud(self._db, self._cloud)
        if not client.is_available():
            raise BusinessApiUnavailable(
                "business api is unavailable; payment edits require online cloud authority"
            )
        return client

    def _invalidate_caches(self) -> None:
        from .business_api_read_models import invalidate_all_read_model_caches

        invalidate_all_read_model_caches(self._db)


class BusinessApiCustomCellMutationAdapter:
    def __init__(self, db, cloud) -> None:
        self._db = db
        self._cloud = cloud

    def save_value(
        self,
        *,
        view_key: str,
        row_key: str,
        column_key: str,
        value: Any,
        project_uid: str,
        source_window: str,
    ) -> None:
        clean_view_key = str(view_key or "").strip()
        clean_row_key = str(row_key or "").strip()
        clean_column_key = str(column_key or "").strip()
        clean_project_uid = str(project_uid or "").strip()
        if clean_view_key not in {_PROJECT_INFO_VIEW, _COST_SUMMARY_VIEW}:
            raise ValueError(f"Unsupported custom cell view: {clean_view_key}")
        if not clean_row_key:
            raise ValueError("row_key is required")
        if not clean_column_key:
            raise ValueError("column_key is required")
        if not clean_project_uid:
            raise ValueError("project_uid is required")
        entity_id = f"{clean_view_key}:{clean_row_key}:{clean_column_key}"
        base_revision = self._custom_cell_revision(
            view_key=clean_view_key,
            row_key=clean_row_key,
            column_key=clean_column_key,
            project_uid=clean_project_uid,
            entity_id=entity_id,
        )
        self._client().commit_mutation(
            {
                "operation": "upsert",
                "entity_type": "custom_cell_value",
                "entity_id": entity_id,
                "base_revision": base_revision,
                "payload": {
                    "view_key": clean_view_key,
                    "row_key": clean_row_key,
                    "column_key": clean_column_key,
                    "project_id": clean_project_uid,
                    "new_value": value,
                    "source_window": str(source_window or clean_view_key),
                },
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        try:
            from .business_api_read_models import invalidate_all_read_model_caches

            invalidate_all_read_model_caches(self._db)
        except Exception as exc:
            print(f"business api custom-cell cache invalidate warning: {exc}")

    def _client(self):
        client = build_business_api_client_from_cloud(self._db, self._cloud)
        if not client.is_available():
            raise BusinessApiUnavailable(
                "business api is unavailable; this edit requires online cloud authority"
            )
        return client

    def _custom_cell_revision(
        self,
        *,
        view_key: str,
        row_key: str,
        column_key: str,
        project_uid: str,
        entity_id: str,
    ) -> int:
        if view_key == _PROJECT_INFO_VIEW:
            envelope = self._client().read_project_info()
            payload = envelope.get("payload") if isinstance(envelope, dict) else None
        else:
            envelope = self._client().read_cost_summary(project_ids=(project_uid,))
            payload = envelope.get("payload") if isinstance(envelope, dict) else None
        if not isinstance(payload, dict):
            raise ValueError(f"business api {view_key} payload is unavailable")
        rows = payload.get("rows")
        if not isinstance(rows, list) or not any(
            str(row.get("row_key") or "").strip() == row_key
            or str((row.get("values") or {}).get("summary_project_id") or "").strip() == project_uid
            for row in rows
            if isinstance(row, dict)
        ):
            raise ValueError(f"Unknown {view_key} row: {row_key}")
        custom_columns = payload.get("custom_columns")
        if not isinstance(custom_columns, list) or not any(
            str(item.get("column_key") or "").strip() == column_key
            for item in custom_columns
            if isinstance(item, dict)
        ):
            raise ValueError(f"Unknown custom column for {view_key}: {column_key}")
        entity_revisions = payload.get("entity_revisions")
        if not isinstance(entity_revisions, dict):
            return 0
        try:
            return int(entity_revisions.get(entity_id) or 0)
        except Exception:
            return 0


class BusinessApiCustomColumnMutationAdapter:
    def __init__(self, db, cloud) -> None:
        self._db = db
        self._cloud = cloud

    def add_column(
        self,
        *,
        view_key: str,
        column_key: str,
        label: str,
        value_type: str = "text",
        order_index: int = 1000,
        created_by: str = "local",
    ) -> None:
        clean_view_key = str(view_key or "").strip()
        clean_column_key = str(column_key or "").strip()
        clean_label = str(label or "").strip()
        if clean_view_key not in {_PROJECT_INFO_VIEW, _COST_SUMMARY_VIEW}:
            raise ValueError(f"Unsupported custom column view: {clean_view_key}")
        if not clean_column_key:
            raise ValueError("column_key is required")
        if not clean_label:
            raise ValueError("label is required")
        base_revision = self._custom_column_revision(
            view_key=clean_view_key,
            column_key=clean_column_key,
        )
        self._client().commit_mutation(
            {
                "operation": "upsert",
                "entity_type": "custom_column",
                "entity_id": f"{clean_view_key}:{clean_column_key}",
                "base_revision": base_revision,
                "payload": {
                    "view_key": clean_view_key,
                    "column_key": clean_column_key,
                    "label": clean_label,
                    "value_type": str(value_type or "text"),
                    "order_index": int(order_index),
                    "created_by": str(created_by or "local"),
                    "is_deleted": 0,
                    "source_window": clean_view_key,
                },
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        try:
            from .business_api_read_models import invalidate_all_read_model_caches

            invalidate_all_read_model_caches(self._db)
        except Exception as exc:
            print(f"business api custom-column cache invalidate warning: {exc}")

    def soft_delete_column(self, *, view_key: str, column_key: str) -> None:
        clean_view_key = str(view_key or "").strip()
        clean_column_key = str(column_key or "").strip()
        if clean_view_key not in {_PROJECT_INFO_VIEW, _COST_SUMMARY_VIEW}:
            raise ValueError(f"Unsupported custom column view: {clean_view_key}")
        if not clean_column_key:
            raise ValueError("column_key is required")
        records = self.list_columns(view_key=clean_view_key, include_deleted=True)
        row = next(
            (
                item
                for item in records
                if str(item.get("column_key") or "").strip() == clean_column_key
            ),
            None,
        )
        if row is None:
            raise ValueError(f"Unknown custom column for {clean_view_key}: {clean_column_key}")
        base_revision = _revision(row)
        self._client().commit_mutation(
            {
                "operation": "upsert",
                "entity_type": "custom_column",
                "entity_id": f"{clean_view_key}:{clean_column_key}",
                "base_revision": base_revision,
                "payload": {
                    "view_key": clean_view_key,
                    "column_key": clean_column_key,
                    "is_deleted": 1,
                    "source_window": clean_view_key,
                },
                "client_mutation_id": uuid.uuid4().hex,
            }
        )
        try:
            from .business_api_read_models import invalidate_all_read_model_caches

            invalidate_all_read_model_caches(self._db)
        except Exception as exc:
            print(f"business api custom-column cache invalidate warning: {exc}")

    def list_columns(self, *, view_key: str, include_deleted: bool = False) -> list[dict[str, Any]]:
        clean_view_key = str(view_key or "").strip()
        if clean_view_key not in {_PROJECT_INFO_VIEW, _COST_SUMMARY_VIEW}:
            raise ValueError(f"Unsupported custom column view: {clean_view_key}")
        payload = self._view_payload(clean_view_key)
        rows = payload.get("all_custom_columns" if include_deleted else "custom_columns")
        if not isinstance(rows, list):
            rows = payload.get("custom_columns") if include_deleted else []
        parsed = [
            dict(item)
            for item in rows
            if isinstance(item, Mapping) and str(item.get("column_key") or "").strip()
        ]
        if not include_deleted:
            parsed = [item for item in parsed if not bool(item.get("is_deleted"))]
        parsed.sort(
            key=lambda item: (
                int(item.get("order_index") or 1000),
                str(item.get("column_key") or "").strip(),
            )
        )
        return parsed

    def _client(self):
        client = build_business_api_client_from_cloud(self._db, self._cloud)
        if not client.is_available():
            raise BusinessApiUnavailable(
                "business api is unavailable; this edit requires online cloud authority"
            )
        return client

    def _view_payload(self, view_key: str) -> dict[str, Any]:
        if view_key == _PROJECT_INFO_VIEW:
            envelope = self._client().read_project_info()
        else:
            envelope = self._client().read_cost_summary()
        payload = envelope.get("payload") if isinstance(envelope, dict) else None
        if not isinstance(payload, dict):
            raise ValueError(f"business api {view_key} payload is unavailable")
        return payload

    def _custom_column_revision(self, *, view_key: str, column_key: str) -> int:
        row = next(
            (
                item
                for item in self.list_columns(view_key=view_key, include_deleted=True)
                if str(item.get("column_key") or "").strip() == column_key
            ),
            None,
        )
        return _revision(row or {})


def _project_identity(row: Mapping[str, Any]) -> ProjectIdentity:
    project_uid = str(row.get("project_uid") or row.get("project_id") or "").strip()
    project_name = str(row.get("project_name") or row.get("name") or "")
    project_number = str(row.get("project_number") or project_uid).strip()
    explicit_parent_uid = str(row.get("explicit_parent_uid") or "").strip() or None
    is_sub_row = bool(row.get("is_sub_row")) or bool(explicit_parent_uid)
    return ProjectIdentity(
        project_uid=project_uid,
        project_number=project_number,
        project_name=project_name,
        explicit_parent_uid=explicit_parent_uid,
        is_sub_row=is_sub_row,
    )


def _vendor_identity(row: Mapping[str, Any]) -> VendorIdentity:
    vendor_uid = str(row.get("vendor_uid") or row.get("vendor_id") or "").strip()
    vendor_number = str(row.get("vendor_number") or "").strip()
    vendor_name = str(row.get("vendor_name") or row.get("name") or "")
    payee_name = str(row.get("payee_name") or vendor_name)
    scope_of_work = str(row.get("scope_of_work") or "")
    return VendorIdentity(
        vendor_uid=vendor_uid,
        vendor_number=vendor_number,
        vendor_name=vendor_name,
        payee_name=payee_name,
        scope_of_work=scope_of_work,
    )


def _revision(row: Mapping[str, Any]) -> int:
    try:
        return int(row.get("revision") or 0)
    except Exception:
        return 0
