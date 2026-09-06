"""A small read-only navigation target; never expose stored inverse payloads."""

VIEWS = {
    "vendor_resolution_override": "flow", "split_row": "flow", "cell_state": "flow", "source_transaction": "flow",
    "contract_row_override": "cost_code", "cost_code_override": "cost_code",
    "project_cost_override": "cost_code", "off_process_cost": "off_process_cost",
    "off_process_payment": "off_process_cost", "project_master": "project_info",
    "project_profile": "project_info", "vendor_master": "supplier",
    "worker_master": "worker_roster", "cost_code_dict": "cost_code_dict",
    "contract_ledger": "contract_ledger", "contract_ledger_line": "contract_ledger",
    "project_budget_version": "project_budget", "project_budget_tab": "project_budget",
}


def first_edit_location(action):
    """One explicit first-edit target per action keeps the ten-entry menu small."""
    commands = action.get("commands") or ()
    if not commands:
        return None
    command = commands[0]
    entity = command.get("entity_type")
    payload = command.get("payload") or {}
    view = VIEWS.get(entity) or (payload.get("view_key") if entity in {"custom_column", "custom_cell_value"} else None)
    if not view or not command.get("entity_id"):
        return None
    result = {"view_key": str(view), "entity_type": str(entity), "entity_id": str(command["entity_id"]),
              "field_key": str(payload.get("field_key") or command.get("field_key") or "")}
    for effect in action.get("effects", ()):
        if effect.get("command_index", 0) != 0 or not isinstance(effect.get("target"), dict):
            continue
        keys = effect["target"].get("keys") or {}
        for key in ("record_id", "row_id", "cost_code", "project_id", "version_id", "row_key", "column_key"):
            if keys.get(key) is not None:
                result.setdefault(key, str(keys[key]))
        if entity == "off_process_payment":
            state = effect.get("after") or effect.get("before") or {}
            parent = state.get("off_process_cost_id") or payload.get("off_process_cost_id")
            if parent:
                result["off_process_cost_id"] = str(parent)
        break
    if entity == "project_budget_version" and command.get("operation") == "rename":
        # A moved budget keeps its version identity; search the current shared
        # workbook rather than the now-absent source project (also after undo).
        for effect in action.get("effects", ()):
            for relation in effect.get("before_versions", ()):
                versions = (relation.get("budget_move") or {}).get("versions", ())
                current = next((row for row in versions if row.get("is_current") and not row.get("is_deleted")), None)
                if current:
                    result.update(project_id="__org__", version_id=str(current["version_id"]))
                    return result
    return result
