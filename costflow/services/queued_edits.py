"""Bounded local proposals; no authority to replay a stored edit."""

from dataclasses import asdict

MAX_WAITING_EDITS = 32


def command_identity(command):
    return command.entity_type, command.entity_id, command.field_key


def replacement_index(queue, entry):
    """Coalesce only safe, unsent scalar updates, without crossing dependencies."""
    command = entry["command"]
    if isinstance(command, (tuple, list)):
        return None
    if (not entry.get("context", {}).get("field_key") or command.payload.get("restore_auto")
            or command.payload.get("field_key") in {"attributed_contract", "contract_ids"}
            or command.field_key in {"attributed_contract", "contract_ids"}):
        return None
    for position in range(len(queue) - 1, -1, -1):
        previous = queue[position]["command"]
        if isinstance(previous, (tuple, list)):
            return None
        if (previous.entity_type, previous.entity_id) != (command.entity_type, command.entity_id):
            continue
        if (command_identity(previous) == command_identity(command)
                and previous.operation == command.operation and previous.revision_scope == command.revision_scope
                and {k: v for k, v in previous.payload.items() if k != "new_value"}
                == {k: v for k, v in command.payload.items() if k != "new_value"}):
            return position
        return None
    return None


def draft_record(entry, status):
    command = entry["command"]
    commands = tuple(command) if isinstance(command, (tuple, list)) else (command,)
    context = entry.get("context") or {}
    return {"id": commands[0].idempotency_key, "status": status,
            "commands": [asdict(item) for item in commands],
            "context": {key: context.get(key) for key in (
                "row_id", "field_key", "proposed_value", "old_value", "scope_identity", "waiting_for_receipt", "never_submitted", "recoverable_failed_retry", "manual_remark_binding", "failed_leaf_marker")}}
