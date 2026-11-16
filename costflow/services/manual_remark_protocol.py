"""Stable manual remark identity and fresh-read verification."""


def _command_shape(command):
    payload = command.payload
    return (
        command.entity_type == "split_row"
        and command.operation == "update"
        and command.field_key == "remark"
        and command.revision_scope == "row"
        and bool(command.entity_id)
        and set(payload) == {"row_id", "project_id", "field_key", "new_value"}
        and payload["row_id"] == command.entity_id
        and isinstance(payload["project_id"], str)
        and bool(payload["project_id"])
        and payload["field_key"] == "remark"
        and (payload["new_value"] is None or isinstance(payload["new_value"], str))
    )


def _stable_contract(command, contract):
    if not _command_shape(command) or not isinstance(contract, dict):
        return None
    identity = contract.get("identity")
    source = contract.get("source")
    record_id = contract.get("record_id")
    if (
        not isinstance(identity, (tuple, list))
        or tuple(identity) != ("split_row", command.entity_id, "remark")
        or not isinstance(source, (tuple, list))
        or len(source) != 2
        or not all(isinstance(item, str) and item for item in source)
        or type(record_id) is not int
        or record_id <= 0
        or contract.get("automatic") is not False
        or contract.get("field_key") != "remark"
    ):
        return None
    return {
        "schema": "manual-split-remark-v1",
        "entity_type": "split_row",
        "entity_id": command.entity_id,
        "field_key": "remark",
        "project_id": command.payload["project_id"],
        "source_key": source[0],
        "record_key": source[1],
        "record_id": record_id,
        "automatic": False,
    }


def capture_manual_remark_binding(command, verified_contract):
    """Capture stable identity only, never a runtime object ID or epoch."""
    binding = _stable_contract(command, verified_contract)
    if binding is None:
        return None
    try:
        expected = int(command.expected_revision)
        current = verified_contract["revision"]
    except (ValueError, TypeError, KeyError):
        return None
    if type(current) is not int or current < 1 or expected != current:
        return None
    return binding


def can_send_after_manual_remark_read(
    command,
    binding,
    current_contract,
    current_descriptor,
    *,
    saved_scope,
    current_scope,
    editable,
    prior_write_resolved,
    complete_verified_read,
    confirmation_generation,
    installed_generation,
):
    """Require a newer verified installation; never choose a replacement OCC.

    The future controller must provide authentic read-generation and permission
    facts. This predicate is not by itself an authority or a sending operation.
    """
    if (
        editable is not True
        or prior_write_resolved is not True
        or complete_verified_read is not True
        or type(confirmation_generation) is not int
        or type(installed_generation) is not int
        or confirmation_generation < 0
        or installed_generation <= confirmation_generation
    ):
        return False

    def semantic(value):
        return (
            tuple(semantic(item) for item in value)
            if isinstance(value, (tuple, list))
            else value
        )

    if semantic(saved_scope) != semantic(current_scope) or not saved_scope:
        return False
    stable = _stable_contract(command, current_contract)
    if stable is None or stable != binding:
        return False
    try:
        if int(command.expected_revision) < 1:
            return False
    except (TypeError, ValueError):
        return False
    if any(
        current_descriptor.get(key) != getattr(command, key)
        for key in (
            "operation",
            "entity_type",
            "entity_id",
            "field_key",
            "revision_scope",
        )
    ):
        return False
    # A new read proves identity/permission, not authority to overwrite a newer
    # value. The original/reconciled command token remains unchanged so server
    # OCC can still reject third-party updates.
    return current_descriptor.get("payload") == {
        key: value for key, value in command.payload.items() if key != "new_value"
    }
