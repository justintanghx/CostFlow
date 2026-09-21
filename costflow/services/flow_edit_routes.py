"""Lossless, construction-scoped sharing of existing FLOW edit descriptors."""

_FLOW_EDIT_FIXED = frozenset({"operation", "entity_type", "field_key", "revision_scope", "options_source"})
_FLOW_EDIT_FIXED_ORDER = tuple(sorted(_FLOW_EDIT_FIXED))
_FLOW_EDIT_ALLOWED = _FLOW_EDIT_FIXED | {"entity_id", "expected_revision", "payload"}
_FLOW_EDIT_FIELDS = frozenset({"recognized_project_name", "recognized_cost_code", "split_amount",
                              "include_in_dynamic", "remark", "recognized_vendor_name", "attributed_contract"})


def _flow_edit_template_key(field, descriptor):
    """Validate each binding without rebuilding its shared template objects."""
    if (field not in _FLOW_EDIT_FIELDS or not isinstance(descriptor, dict)
            or not _FLOW_EDIT_ALLOWED.issuperset(descriptor)
            or not isinstance(descriptor.get("payload"), dict)
            or not isinstance(descriptor.get("entity_id"), str)
            or type(descriptor.get("expected_revision")) is not int):
        return None
    # A fixed-position internal key avoids allocating a (name, value) tuple for
    # every field of every descriptor, twice per row (catalog and bindings).
    # None represents absence only; an explicitly non-string field stays inline.
    fixed = []
    for key in _FLOW_EDIT_FIXED_ORDER:
        if key in descriptor:
            value = descriptor[key]
            if not isinstance(value, str):
                return None
        else:
            value = None
        fixed.append(value)
    payload_field = descriptor["payload"].get("field_key")
    if payload_field is not None and not isinstance(payload_field, str):
        return None
    fixed_payload = (("field_key", payload_field),) if "field_key" in descriptor["payload"] else ()
    return field, tuple(fixed), fixed_payload


def compact_flow_edit_routes(mutations, templates):
    """Release repeated route dictionaries as owned rows are normalized.

    The cache belongs to one complete construction. Unknown descriptors remain
    untouched; no permission, route or value is inferred by this representation.
    """
    from costflow.services.flow_row_store import FlowEditBindings, freeze_flow_value

    if not isinstance(mutations, dict):
        return mutations
    bindings, variables = {}, {}
    for field, descriptor in mutations.items():
        key = _flow_edit_template_key(field, descriptor)
        if key is None:
            return mutations
        template = templates.get(key)
        if template is None:
            template = freeze_flow_value({"field": field, "descriptor": {
                name: value for name, value in descriptor.items() if name in _FLOW_EDIT_FIXED},
                "payload": dict(key[2])})
            templates[key] = template
        variable = {name: value for name, value in descriptor["payload"].items() if name != "field_key"}
        if all(type(value) is str for value in variable.values()):
            variable_key = tuple(sorted(variable.items()))
            if variable_key not in variables:
                variables[variable_key] = freeze_flow_value(variable)
            variable = variables[variable_key]
        else:
            variable = freeze_flow_value(variable)
        bindings[field] = (template, descriptor["entity_id"], descriptor["expected_revision"], variable)
    return FlowEditBindings(bindings)
