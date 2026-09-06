"""Personal column edits and exact own cell/column history boundaries."""

from copy import deepcopy

from .repository import MutationRejected

COLUMN_FIELDS = ("label", "value_type", "order_index", "is_deleted")
MAX_COLUMN_HISTORY_CELLS = 10_000


async def lock_custom_columns(cur, bodies, user):
    """Lock every column before revisions; cells share, metadata edits exclude."""
    from .postgres_mutations import _canonical_entity_parts

    identities = {}
    for body in bodies:
        if body.entity_type == "custom_column":
            view, column = _canonical_entity_parts(body, "view_key", "column_key")
            exclusive = True
        elif body.entity_type == "custom_cell_value":
            view, _row, column = _canonical_entity_parts(body, "view_key", "row_key", "column_key")
            exclusive = False
        else:
            continue
        if view in {"project_info", "cost_summary"} and column.startswith("custom_"):
            identities[view, column] = identities.get((view, column), False) or exclusive
    for (view, column), exclusive in sorted(identities.items()):
        function = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
        await cur.execute(f"select {function}(hashtextextended(%s,0))",
                          (f"costflow-column:{user.org_id}:{view}:{column}",))


def column_target(body):
    from .postgres_mutations import _canonical_entity_parts

    if body.entity_type != "custom_column" or body.operation != "upsert":
        return None
    view, column = _canonical_entity_parts(body, "view_key", "column_key")
    if view not in {"project_info", "cost_summary"} or not column.startswith("custom_"):
        return None
    return {"table": "cloud_custom_columns", "keys": {"view_key": view, "column_key": column},
            "fields": list(COLUMN_FIELDS), "value_field": "label"}


def column_inverse(body, effects, *, side):
    if body.entity_type != "custom_column":
        return None
    desired = effects[0][side]
    payload = {**effects[0]["target"]["keys"], **(desired or {"is_deleted": True})}
    return body.model_copy(update={"operation": "upsert", "payload": payload})


async def column_cells_guard(cur, target, user):
    # The caller holds the column row lock. Cell writers take its shared lock,
    # including new cells, so no predicate lock or cell-value copy is needed.
    await cur.execute("select row_key,revision,is_deleted from cloud_custom_cell_values "
                      "where org_id=%s and view_key=%s and column_key=%s order by row_key limit %s",
                      (user.org_id, target["keys"]["view_key"], target["keys"]["column_key"], MAX_COLUMN_HISTORY_CELLS + 1))
    result = [dict(row) for row in await cur.fetchall()]
    if len(result) > MAX_COLUMN_HISTORY_CELLS:
        raise MutationRejected(409, "edit_history_capacity", "this column exceeds the supported editable project-row count")
    return result


def rebase_column_relations(history, original, effects, updated, *, side):
    """Own restoration may bridge one exact revision; other writers stay stale."""
    if original.entity_type not in {"custom_column", "custom_cell_value"} or not effects:
        return
    moved, current = effects[0], updated[0]
    keys = moved["target"]["keys"]
    if keys["view_key"] == "metrics":
        return
    boundary = moved[f"{side}_revision"]
    desired = moved[side]
    if original.entity_type == "custom_cell_value":
        now = {key: current["row_state"][key] for key in ("row_key", "revision", "is_deleted")}
        prior = ({"row_key": keys["row_key"], "revision": boundary,
                  "is_deleted": desired["is_deleted"] if desired else 1} if boundary else None)
        for action in history.actions:
            for effect in action["effects"]:
                if (effect["target"]["table"] != "cloud_custom_columns"
                        or effect["target"]["keys"] != {key: keys[key] for key in ("view_key", "column_key")}):
                    continue
                related = effect["related"]
                matching = next((item for item in related if item["row_key"] == keys["row_key"]), None)
                if matching == prior:
                    effect["related"] = sorted(
                        [item for item in related if item["row_key"] != keys["row_key"]] + [deepcopy(now)],
                        key=lambda item: item["row_key"],
                    )
    else:
        now = {key: current["row_state"][key] for key in ("view_key", "column_key", "revision", "value_type", "is_deleted")}
        for action in history.actions:
            for effect in action["effects"]:
                if effect["target"]["table"] != "cloud_custom_cell_values" or len(effect["related"]) != 1:
                    continue
                prior = effect["related"][0]
                if (prior.get("revision") == boundary
                        and {key: value for key, value in prior.items() if key != "revision"}
                        == {key: value for key, value in now.items() if key != "revision"}):
                    effect["related"] = [deepcopy(now)]


def column_description(body, before, after):
    old, new = before[0]["state"], after[0]["state"]
    label = (new or old or {}).get("label", "")
    result = {}
    for language, title in (("zh", "自定义列"), ("en", "Custom column")):
        if new and new["is_deleted"]:
            action = "删除" if language == "zh" else "Delete"
        elif not old:
            action = "新增" if language == "zh" else "Add"
        elif old["is_deleted"]:
            action = "恢复" if language == "zh" else "Restore"
        else:
            names = {"label": ("名称", "Name"), "value_type": ("类型", "Type"), "order_index": ("顺序", "Order")}
            action = "; ".join(f"{names[key][language == 'en']} {old[key]} → {new[key]}"
                               for key in names if old[key] != new[key])
        view = before[0]["target"]["keys"]["view_key"]
        view_label = {"project_info": ("项目资料", "Project information"), "cost_summary": ("成本汇总", "Cost summary")}[view]
        result[language] = f"{view_label[language == 'en']} · {title} {label} · {action}"[:1200]
    return result
