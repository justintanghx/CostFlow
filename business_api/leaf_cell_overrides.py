"""Leaf-local value precedence shared by canonical facts and Flow presentation."""

LEAF_EDIT_FIELDS = frozenset({"include_in_dynamic", "remark", "recognized_vendor_name", "attributed_contract"})


def require_explicit_flow_scope(payload, identities):
    """Old record-wide writes cannot silently substitute for a leaf edit."""
    from .repository import MutationRejected

    if len(identities) <= 1:
        return
    rows = sorted(str(row["row_id"]) for row in identities)
    claimed = payload.get("affected_row_ids")
    if (payload.get("operation_scope") != "flow" or not isinstance(claimed, list)
            or sorted(str(row_id) for row_id in claimed) != rows):
        raise MutationRejected(409, "flow_scope_confirmation_required",
                               "this operation affects multiple leaf rows; use a leaf edit or review the complete flow scope")


def leaf_override_sql(field: str, fallback: str, *, alias: str = "manual") -> str:
    """Presence, including an explicit empty/false value, wins over flow/source."""
    if field not in LEAF_EDIT_FIELDS | {"recognized_vendor_id"} or not alias.isidentifier():
        raise ValueError("invalid leaf override field or alias")
    overrides = f"{alias}.leaf_overrides_json::jsonb"
    return f"case when {overrides} ? '{field}' then {overrides}->>'{field}' else {fallback} end"


def effective_recognized_code_sql(alias: str = "leaf") -> str:
    if not alias.isidentifier():
        raise ValueError("invalid leaf alias")
    return (f"case when {alias}.recognized_cost_code_state in ('user','manual_override') "
            f"then coalesce({alias}.recognized_cost_code,'') else "
            f"coalesce(nullif({alias}.recognized_cost_code,''),{alias}.cost_code,'') end")


def unlisted_supplier_caption_sql() -> str:
    """Effective non-master group caption, including deliberately empty edits."""
    return ("coalesce(fact.leaf_vendor_name, case when resolution.is_user_override or "
            "resolution.recognition_schema_version in ('vendor_names.v7','vendor_names.v8','vendor_names.v9','vendor_names.v10','vendor_names.v11','vendor_names.v12','vendor_names.v13','vendor_names.v14','vendor_names.v15','vendor_names.v16') then resolution.recognized_vendor_name end, "
            "nullif(resolution.raw_payee,''), fact.payee, '')")


def recognized_vendor_caption_sql(raw: str = "source.payee") -> str:
    return ("case when vendor.is_user_override or vendor.recognition_schema_version in ('vendor_names.v8','vendor_names.v9','vendor_names.v10','vendor_names.v11','vendor_names.v12','vendor_names.v13','vendor_names.v14','vendor_names.v15','vendor_names.v16') "
            "then coalesce(vendor.recognized_vendor_name,'') "
            f"else coalesce(nullif(vendor.recognized_vendor_name,''),{raw},'') end")
