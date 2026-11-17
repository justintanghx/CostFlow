"""Recover only explicitly unsent proposals; never replay journal deliveries."""

from dataclasses import asdict

from costflow.services.pending_edit import edit_commands


def waiting_draft_supported(command, context):
    """Version-one intents with matching acceptance and restart contracts."""
    payload = getattr(command, "payload", None)
    if isinstance(command, (tuple, list)) or not isinstance(payload, dict) or payload.get("restore_auto"):
        return False
    if "new_value" not in command.payload or isinstance(
        command.payload["new_value"], (dict, list, tuple)
    ):
        return False
    if getattr(command, "entity_type", None) == "cost_code_override":
        return bool(context.get("field_key"))
    # Only two ordinary text fields have been qualified. Identity/name, enums,
    # money, arbitrary profile keys and non-row revision authorities are not
    # inferred safe just because their entity type is project_profile.
    fields = {
        ("cost_summary", "summary_cost_owner"): "cost_owner",
        ("cost_summary", "summary_latest_progress"): "latest_progress",
        ("project_info", "project_info_cost_owner"): "cost_owner",
        ("project_info", "project_info_latest_progress"): "latest_progress",
    }
    scope = context.get("scope_identity")
    if not isinstance(scope, (tuple, list)) or len(scope) != 5:
        return False
    field = fields.get((scope[3], context.get("field_key")))
    return bool(
        getattr(command, "entity_type", None) == "project_profile"
        and getattr(command, "operation", None) == "upsert"
        and getattr(command, "entity_id", None)
        and getattr(command, "revision_scope", None) == "row"
        and field
        and getattr(command, "field_key", None) == field
        and set(command.payload) == {"field_key", "new_value"}
        and command.payload["field_key"] == field
        and (
            command.payload["new_value"] is None
            or isinstance(command.payload["new_value"], str)
        )
    )


def recover_waiting_drafts(records, scope_identity, metadata, excluded_ids):
    def semantic(value):
        return (
            tuple(semantic(item) for item in value) if isinstance(value, (tuple, list)) else value
        )

    restored = []
    for record in records:
        context = record.get("context") or {}
        if (
            record.get("status") != "queued"
            or not (context.get("waiting_for_receipt") is True
                    or context.get("recoverable_failed_retry") is True)
            or context.get("never_submitted") is not True
            or semantic(context.get("scope_identity")) != semantic(scope_identity)
            or record.get("id") in excluded_ids
        ):
            continue
        try:
            commands = edit_commands(
                {
                    "kind": "mutation_single",
                    "idempotency_key": record["id"],
                    "commands": record["commands"],
                }
            )
        except (TypeError, ValueError, KeyError):
            continue
        if len(commands) != 1:
            continue
        command = commands[0]
        # The initial recovery contract covers the owner's two scalar override
        # targets. Atomic batches, leaf materialization and restore-auto remain
        # visible drafts, not inferred executable commands.
        manual = context.get("manual_remark_binding")
        if context.get("recoverable_failed_retry") is True and not manual:
            continue
        if manual:
            from costflow.services.manual_remark_protocol import _stable_contract
        elif not waiting_draft_supported(command, context):
            continue
        matches = []
        for row_id, meta in metadata.items():
            field = context.get("field_key")
            descriptor = (meta.get("field_mutations") or {}).get(field) or {}
            if field not in (meta.get("editable_fields") or ()):
                continue
            if manual and _stable_contract(command, meta.get("manual_remark_contract")) != manual:
                continue
            if any(
                str(descriptor.get(key) or default) != str(getattr(command, key) or default)
                for key, default in [
                    ("operation", ""),
                    ("entity_type", ""),
                    ("entity_id", ""),
                    ("field_key", ""),
                    ("revision_scope", "row"),
                ]
            ):
                continue
            expected_payload = descriptor.get("payload") or {}
            if {
                key: value for key, value in command.payload.items() if key != "new_value"
            } != expected_payload:
                continue
            matches.append(row_id)
        if len(matches) != 1:
            continue
        restored.append(
            {
                "command": command,
                "context": {
                    **context,
                    "row_id": matches[0],
                    "scope_identity": semantic(scope_identity),
                    **({"leaf_edit_contract": metadata[matches[0]]["manual_remark_contract"],
                        "kwargs": asdict(command), "factory": type(command)} if manual else {}),
                },
            }
        )
        excluded_ids.add(record["id"])
    return restored
