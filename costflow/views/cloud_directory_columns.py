"""Directory columns declared by a verified cloud snapshot, never local business cache."""

from .grid_columns import GridColumn, ViewMode, visible_columns


def directory_columns(snapshot, mode, hidden_keys=()):
    if mode not in {ViewMode.PROJECT_INFO, ViewMode.COST_SUMMARY}:
        return None
    presentation = getattr(snapshot, "presentation", {}) or {}
    declared = (presentation.get("metadata") or {}).get("custom_columns") or []
    if not declared:
        return None
    hidden = set(hidden_keys)
    columns = list(visible_columns(mode, hidden))
    group = visible_columns(mode, set())[0].group_id
    seen = {column.key for column in columns}
    for column in declared:
        key = str(column.get("column_key") or "")
        if not key.startswith("custom_") or key in seen:
            raise ValueError("cloud custom column identity is invalid")
        seen.add(key)
        if column.get("is_deleted") or key in hidden:
            continue
        # Visibility is not write authority. GridRow.editable_override still
        # comes from this snapshot's field_mutations/capabilities.
        columns.append(GridColumn(key, str(column.get("label") or key), group,
                                  editable=False, width=140, visible_modes={mode}))
    return columns
