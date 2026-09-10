"""Leaf-local value precedence shared by canonical facts and Flow presentation."""

LEAF_EDIT_FIELDS = frozenset({"include_in_dynamic", "remark", "recognized_vendor_name"})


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
