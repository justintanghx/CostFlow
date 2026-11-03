"""Bounded personal business-edit history, independent of presentation widgets."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass, field

from .repository import MutationRejected

HISTORY_LIMIT = 10
MAX_ACTION_EFFECTS = 4000
MAX_ACTION_BYTES = 4 * 1024 * 1024


def action_size(action, *, effects_used=0, bytes_used=0):
    """Stop before retaining/copying an oversized interactive edit."""
    effects = effects_used + len(action.get("effects", ()))
    if effects > MAX_ACTION_EFFECTS:
        raise MutationRejected(413, "edit_history_capacity", "this edit affects too many rows; select fewer rows")
    size = bytes_used
    for chunk in json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).iterencode(action):
        size += len(chunk.encode("utf-8"))
        if size > MAX_ACTION_BYTES:
            raise MutationRejected(413, "edit_history_capacity", "this edit contains too much information to undo safely; select fewer rows")
    return effects, size


class PendingActions(list):
    """Accumulate one atomic batch within the same action capacity."""

    def __init__(self):
        super().__init__()
        self.effects_used = self.bytes_used = 0

    def append(self, action):
        effects, size = action_size(action, effects_used=self.effects_used, bytes_used=self.bytes_used)
        super().append(action)
        self.effects_used, self.bytes_used = effects, size


@dataclass
class EditHistory:
    revision: int = 0
    cursor: int = 0
    actions: list[dict] = field(default_factory=list)

    @classmethod
    def from_record(cls, record):
        result = cls(int(record.get("revision") or 0), int(record.get("cursor") or 0),
                     deepcopy(record.get("actions") or []))
        if not 0 <= result.cursor <= len(result.actions) <= HISTORY_LIMIT:
            raise MutationRejected(409, "edit_history_invalid", "edit history requires recovery")
        if len({item["action_id"] for item in result.actions}) != len(result.actions):
            raise MutationRejected(409, "edit_history_invalid", "edit history identity is inconsistent")
        return result

    def public(self):
        from .edit_history_location import first_edit_location

        def item(action):
            return {**{key: deepcopy(action[key]) for key in
                    ("action_id", "description", "project_ids", "created_at", "edit_count")},
                    "location": first_edit_location(action)}

        return {"revision": self.revision,
                "undo": [item(action) for action in reversed(self.actions[:self.cursor])],
                "redo": [item(action) for action in self.actions[self.cursor:]],
                "limit": HISTORY_LIMIT}

    def append(self, action):
        """Called only after a successful, semantically changed business edit."""
        if not action.get("effects"):
            return False
        action_size(action)
        self.actions = self.actions[:self.cursor]
        self.actions.append(deepcopy(action))
        self.actions = self.actions[-HISTORY_LIMIT:]
        self.cursor = len(self.actions)
        self.revision += 1
        return True

    def selected(self, *, direction, target_action_id, expected_revision):
        if expected_revision != self.revision:
            raise MutationRejected(409, "edit_history_stale", "your edit history changed; refresh it")
        if direction not in {"undo", "redo"}:
            raise MutationRejected(400, "invalid_history_direction", "direction must be undo or redo")
        indices = (range(self.cursor - 1, -1, -1) if direction == "undo"
                   else range(self.cursor, len(self.actions)))
        selected = []
        for index in indices:
            selected.append(index)
            if self.actions[index]["action_id"] == target_action_id:
                return tuple(selected)
        raise MutationRejected(409, "edit_history_target_missing",
                               "that edit is outside the current undo/redo range")

    def finish_move(self, indices, *, direction):
        """Advance once after the complete selected transaction succeeds."""
        self.cursor = indices[-1] if direction == "undo" else indices[-1] + 1
        self.revision += 1

    def rebase_guard(self, *, target, previous_revision, revision, state, row_state=None, related=None):
        """Only bridge the exact earlier boundary restored by our own action.

        Equal values alone never authorize an ABA overwrite. A different
        writer's intervening revision cannot be bridged by this operation.
        """
        for index, action in enumerate(self.actions):
            side = "after" if index < self.cursor else "before"
            for effect in action["effects"]:
                candidate = effect["target"]
                same_target = candidate == target
                candidate_state = state
                if row_state is not None and isinstance(candidate, dict) and isinstance(target, dict):
                    same_target = candidate["table"] == target["table"] and candidate["keys"] == target["keys"]
                    candidate_state = {key: row_state.get(key) for key in candidate["fields"]}
                    if "_api_manual_values" in row_state:
                        candidate_state["_api_manual_values"] = row_state["_api_manual_values"]
                    if effect[side] is None and row_state.get("is_deleted"):
                        candidate_state = None
                if (same_target
                        and effect["guard_revision"] == previous_revision
                        and effect[side] == candidate_state
                        and (related is None or effect.get("related") == related)):
                    effect["guard_revision"] = revision
                    effect[f"{side}_revision"] = revision


async def load_history(cur, user, *, lock=False):
    if lock:
        await cur.execute(
            """insert into business_edit_history(org_id,user_id) values(%s,%s)
            on conflict(org_id,user_id) do nothing""", (user.org_id, user.user_id),
        )
    await cur.execute(
        "select revision,cursor,actions from business_edit_history where org_id=%s and user_id=%s"
        + (" for update" if lock else ""), (user.org_id, user.user_id),
    )
    return EditHistory.from_record(dict(await cur.fetchone() or {}))


async def save_history(cur, user, history):
    from psycopg.types.json import Jsonb

    await cur.execute(
        """update business_edit_history set revision=%s,cursor=%s,actions=%s,updated_at=now()
        where org_id=%s and user_id=%s""",
        (history.revision, history.cursor, Jsonb(history.actions), user.org_id, user.user_id),
    )


async def publish_history_revision(cur, user, history, *, operation_id, diagnostics_id):
    """Wake the owner's other windows without broadcasting edit descriptions."""
    import uuid

    from .change_events import canonical_content_hash
    from .models import MutationDryRunRequest
    from .postgres_repository import _append_change_event

    payload = {"revision": history.revision}
    notification_id = f"history-{uuid.uuid4().hex}"
    await _append_change_event(
        cur, body=MutationDryRunRequest(operation="refresh", entity_type="edit_history", entity_id=user.user_id,
                                       client_mutation_id=notification_id),
        user=user, audit_id=notification_id, operation_id=operation_id,
        diagnostics_id=diagnostics_id, revision=history.revision, authoritative=payload,
        content_hash=canonical_content_hash(payload),
    )
