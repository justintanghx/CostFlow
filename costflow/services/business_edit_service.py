"""Cloud-ready envelopes for explicit business edits.

This service is intentionally thin.  It records the user intent that created a
sync_queue item while leaving the existing local write and mirror push behavior
unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..db import Database
from ..master_data_sync import LOCAL_ORG_ID
from .sync_contracts import ChangeEnvelope, MutationContext

CHANGE_ENVELOPE_PAYLOAD_KEY = "_change_envelope"

ENTITY_KEY_COLUMNS: dict[str, tuple[str, ...]] = {
    "account_request": ("id",),
    "budget_row": ("id",),
    "budget_tab": ("project_id",),
    "budget_version": ("project_id", "version_id"),
    "cell_state": ("record_id", "column"),
    "contract_ledger": ("id",),
    "contract_ledger_line": ("id",),
    "contract_row_override": ("id",),
    "cost_code_dict": ("code",),
    "cost_code_override": ("project_id", "cost_code", "field_key"),
    "cost_snapshot": ("id",),
    "custom_column": ("view_key", "column_key"),
    "labor_entry": ("id",),
    "off_process_cost": ("id",),
    "payment_match": ("id",),
    "permission_role": ("user_id",),
    "permission_rule": ("id",),
    "project_cost_override": ("project_id", "field_key"),
    "project_mapping": ("source_project_token",),
    "project_master": ("project_id",),
    "project_profile": ("project_id",),
    "report_definition": ("id",),
    "report_version": ("id",),
    "rescue_request": ("id",),
    "source_row": ("source_key", "record_key"),
    "split_row": ("row_id",),
    "user_column_pref": ("user_id", "view_key"),
    "vendor_mapping": ("source_vendor_token",),
    "vendor_master": ("vendor_id",),
    "worker_master": ("id",),
}

_LOCAL_METADATA_KEYS = {
    CHANGE_ENVELOPE_PAYLOAD_KEY,
    "client_request_id",
    "outbox_created_by",
}


class BusinessEditService:
    """Build cloud-ready mutation envelopes for user-initiated business edits."""

    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.org_id = org_id

    def mirror_update(
        self,
        *,
        entity_type: str,
        entity_key: str,
        primary_key: Mapping[str, Any],
        patch: Mapping[str, Any],
        actor_user_id: str,
        action: str,
        project_id: str = "",
        base_revision: int | None = None,
        reason: str = "",
        source_module: str = "",
    ) -> ChangeEnvelope:
        context = MutationContext.user_action(
            actor_user_id=actor_user_id,
            action=action,
            entity_type=entity_type,
            entity_key=entity_key,
            project_id=project_id,
        )
        return ChangeEnvelope(
            entity=entity_type,
            primary_key=dict(primary_key),
            patch=dict(patch),
            base_revision=base_revision,
            reason=reason,
            source_module=source_module,
            context=context,
        )

    @staticmethod
    def payload(envelope: ChangeEnvelope) -> dict[str, Any]:
        context = envelope.context
        return {
            "entity": envelope.entity,
            "primary_key": dict(envelope.primary_key),
            "patch": dict(envelope.patch),
            "base_revision": envelope.base_revision,
            "base_row_hash": envelope.base_row_hash,
            "delete_flag": envelope.delete_flag,
            "reason": envelope.reason,
            "source_module": envelope.source_module,
            "actor_user_id": context.actor_user_id if context else "",
            "action": context.action if context else "",
            "project_id": context.project_id if context else "",
            "client_request_id": context.client_request_id if context else "",
            "created_at": context.created_at if context else None,
        }


def ensure_change_envelope_payload(
    payload: Mapping[str, Any],
    *,
    entity_type: str,
    entity_key: str,
    action: str,
    source_module: str,
) -> dict[str, Any]:
    """Return a payload that always carries a cloud-ready change envelope."""

    out = dict(payload or {})
    if CHANGE_ENVELOPE_PAYLOAD_KEY in out:
        return out
    primary_key = _infer_primary_key(entity_type, entity_key, out)
    patch = {
        key: value
        for key, value in out.items()
        if key not in primary_key and key not in _LOCAL_METADATA_KEYS
    }
    actor = _infer_actor(out)
    envelope = ChangeEnvelope(
        entity=entity_type,
        primary_key=primary_key,
        patch=patch,
        base_revision=_as_int(out.get("base_revision") or out.get("revision")),
        delete_flag=str(action).lower() == "delete" or int(out.get("is_deleted") or 0) == 1,
        reason=str(action or ""),
        source_module=source_module,
        context=MutationContext.user_action(
            actor_user_id=actor,
            action=f"{entity_type}.{action or 'upsert'}",
            entity_type=entity_type,
            entity_key=entity_key,
            project_id=str(out.get("project_id") or ""),
            client_request_id=str(out.get("client_request_id") or ""),
        ),
    )
    out[CHANGE_ENVELOPE_PAYLOAD_KEY] = BusinessEditService.payload(envelope)
    return out


def _infer_primary_key(
    entity_type: str, entity_key: str, payload: Mapping[str, Any]
) -> dict[str, Any]:
    primary: dict[str, Any] = {}
    if "org_id" in payload:
        primary["org_id"] = payload.get("org_id")
    for key in ENTITY_KEY_COLUMNS.get(entity_type, ()):
        if key in payload:
            primary[key] = payload.get(key)
    if len(primary) <= (1 if "org_id" in primary else 0):
        primary["entity_key"] = entity_key
    return primary


def _infer_actor(payload: Mapping[str, Any]) -> str:
    for key in ("updated_by", "created_by", "user_id", "actor_user_id"):
        value = payload.get(key)
        if value:
            return str(value)
    return "local"


def _as_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
