"""Shared sync mutation contracts.

These dataclasses describe user-intended writes.  They are deliberately small:
controllers/use-case services can create them now, and the same shape can later
move behind a cloud API without changing the business meaning of a write.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class MutationContext:
    """Who intentionally changed what, before it becomes an outbox item."""

    actor_user_id: str
    action: str
    entity_type: str
    entity_key: str
    project_id: str = ""
    client_request_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    created_at: float = field(default_factory=time.time)

    @classmethod
    def user_action(
        cls,
        *,
        actor_user_id: str,
        action: str,
        entity_type: str,
        entity_key: str,
        project_id: str = "",
        client_request_id: str = "",
    ) -> MutationContext:
        return cls(
            actor_user_id=actor_user_id or "local",
            action=action,
            entity_type=entity_type,
            entity_key=entity_key,
            project_id=project_id,
            client_request_id=client_request_id or uuid.uuid4().hex,
        )


@dataclass(frozen=True)
class ChangeEnvelope:
    """A cloud-ready row mutation with an explicit base version/hash."""

    entity: str
    primary_key: Mapping[str, Any]
    row_payload: Mapping[str, Any] = field(default_factory=dict)
    patch: Mapping[str, Any] = field(default_factory=dict)
    base_revision: int | None = None
    base_row_hash: str = ""
    delete_flag: bool = False
    reason: str = ""
    source_module: str = ""
    context: MutationContext | None = None
