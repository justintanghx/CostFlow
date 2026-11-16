"""Explicit failed manual remarks only; no inference or submission."""

from costflow.services.manual_remark_protocol import _stable_contract
from costflow.services.pending_edit import edit_commands


def semantic(value):
    return (
        tuple(semantic(v) for v in value) if isinstance(value, (list, tuple)) else value
    )


def failure_marker(command, contract, status):
    binding = _stable_contract(command, contract)
    if status not in {400, 409, 422} or binding is None:
        return None
    return {
        "schema": "failed-manual-remark-v1",
        "request_id": command.idempotency_key,
        "status_code": status,
        "binding": binding,
    }


def validated_failure(record, identity):
    context = record.get("context") or {}
    marker = context.get("failed_leaf_marker") or {}
    if (
        record.get("status") != "failed"
        or marker.get("schema") != "failed-manual-remark-v1"
        or marker.get("request_id") != record.get("id")
        or marker.get("status_code") not in {400, 409, 422}
        or semantic(context.get("scope_identity", ()))[:2] != tuple(identity)[::-1]
    ):
        raise ValueError("unqualified failed proposal")
    (command,) = edit_commands(
        {
            "kind": "mutation_single",
            "idempotency_key": record["id"],
            "commands": record["commands"],
        }
    )
    binding = marker.get("binding") or {}
    contract = {
        "identity": (
            binding.get("entity_type"),
            binding.get("entity_id"),
            binding.get("field_key"),
        ),
        "source": (binding.get("source_key"), binding.get("record_key")),
        "record_id": binding.get("record_id"),
        "field_key": binding.get("field_key"),
        "automatic": binding.get("automatic"),
    }
    if failure_marker(command, contract, marker["status_code"]) != marker:
        raise ValueError("failed identity mismatch")
    rejection = record.get("rejection")
    if rejection and rejection.get("status_code") != marker["status_code"]:
        raise ValueError("rejection mismatch")
    return command, marker


def validate_replacement(old, new, identity):
    command, marker = validated_failure(old, identity)
    if (
        new.get("status") != "queued"
        or new.get("id") == old["id"]
        or new.get("rejection")
    ):
        raise ValueError("replacement must be a new unsent proposal")
    (proposed,) = edit_commands(
        {
            "kind": "mutation_single",
            "idempotency_key": new["id"],
            "commands": new["commands"],
        }
    )
    if semantic(new.get("context", {}).get("scope_identity")) != semantic(
        old["context"].get("scope_identity")
    ):
        raise ValueError("replacement scope changed")
    keys = ("entity_type", "entity_id", "field_key", "operation", "revision_scope")
    if (
        any(getattr(command, k) != getattr(proposed, k) for k in keys)
        or {k: v for k, v in command.payload.items() if k != "new_value"}
        != {k: v for k, v in proposed.payload.items() if k != "new_value"}
        or not (
            proposed.payload.get("new_value") is None
            or isinstance(proposed.payload.get("new_value"), str)
        )
    ):
        raise ValueError("replacement target changed")


def unambiguous_failures(records, identity, scope, excluded_ids):
    """Never select an older failure merely because SQLite returned it first.

    A changed source binding on the same logical target is also ambiguous;
    current metadata must not choose between unsuperseded historical intents.
    """
    groups = {}
    for record in records:
        try:
            command, marker = validated_failure(record, identity)
        except (ValueError, TypeError, KeyError):
            continue
        if semantic(record["context"].get("scope_identity")) != semantic(scope):
            continue
        key = (
            semantic(scope),
            command.entity_type,
            command.entity_id,
            command.field_key,
        )
        groups.setdefault(key, []).append((record, command, marker))
    result = []
    for entries in groups.values():
        if len(entries) != 1:
            continue
        record, command, marker = entries[0]
        if command.idempotency_key not in excluded_ids:
            result.append((record, command, marker))
    return result
