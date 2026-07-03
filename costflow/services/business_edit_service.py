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
