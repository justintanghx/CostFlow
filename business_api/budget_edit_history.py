"""Explicit budget-tab and changed-input inverses, without workbook copies."""

from .repository import MutationRejected

JSON_INPUTS = {"snapshot": "snapshot_json", "recognized": "recognized_json", "column_label_map": "column_label_map_json"}
SCALAR_INPUTS = ("budget_amount", "header_row_number", "summary_row_index", "summary_row_manual")


def budget_update_target(body):
    from .postgres_mutations import _canonical_project_id

    if body.entity_type != "project_budget_version" or body.operation != "update_current":
        return None
    return {"table": "cloud_project_budget_versions", "keys": {"project_id": _canonical_project_id(body)},
            "fields": [*SCALAR_INPUTS, *(column + "_hash" for column in JSON_INPUTS.values()), "is_current", "is_deleted"],
            "value_field": "budget_amount"}


async def budget_current_targets(cur, body, user):
    target = budget_update_target(body)
    if target is None:
        return []
    await cur.execute("select version_id from cloud_project_budget_versions where org_id=%s and project_id=%s "
                      "and is_current=1 and coalesce(is_deleted,0)=0 order by version_id limit 2",
                      (user.org_id, target["keys"]["project_id"]))
    rows = await cur.fetchall()
    if len(rows) != 1:
        raise MutationRejected(409, "edit_history_conflict", "current budget version is missing or ambiguous; refresh before editing")
    target["keys"]["version_id"] = rows[0]["version_id"]
    return [target]


def prepare_budget_inputs(row):
    import json

    from .change_events import canonical_content_hash

    for column in JSON_INPUTS.values():
        value = row.get(column)
        if isinstance(value, str):
            value = json.loads(value or "{}")
        row[column] = value if value is not None else {}
        row[column + "_hash"] = canonical_content_hash(row[column])


def budget_values(row):
    return {**{key: row.get(key) for key in SCALAR_INPUTS}, **{key: row[column] for key, column in JSON_INPUTS.items()}}


def budget_history_command(body, effects):
    if budget_update_target(body) is None:
        return body.model_dump(mode="json")
    # Delta values live once in effects. Do not duplicate the incoming workbook
    # in each retained history command; its original audit remains authoritative.
    return body.model_copy(update={"payload": {"project_id": effects[0]["target"]["keys"]["project_id"]}}).model_dump(mode="json")


async def apply_budget_update_inverse(cur, body, user, effects, *, side):
    from .budget_input_delta import restore_budget_inputs
    from .postgres_mutations import apply_typed_mutation

    keys = effects[0]["target"]["keys"]
    await cur.execute("select * from cloud_project_budget_versions where org_id=%s and project_id=%s and version_id=%s for update",
                      (user.org_id, keys["project_id"], keys["version_id"]))
    row = dict(await cur.fetchone())
    prepare_budget_inputs(row)
    desired = restore_budget_inputs(budget_values(row), effects[0]["budget_delta"], side=side)
    await apply_typed_mutation(cur, body.model_copy(update={"payload": {"project_id": keys["project_id"], **desired}}), user)


async def budget_tab_guard(cur, target, user):
    await cur.execute("select project_id,revision,is_deleted from cloud_project_budget_tabs where org_id=%s and project_id=%s",
                      (user.org_id, target["keys"]["project_id"]))
    return [dict(row) for row in await cur.fetchall()]


def rebase_budget_relations(history, original, effects, updated, *, side):
    if original.entity_type != "project_budget_version" or not effects:
        return
    moved, current = effects[0], updated[0]
    keys = moved["target"]["keys"]
    boundary, desired = moved[f"{side}_revision"], moved[side]
    if moved["target"]["table"] == "cloud_project_budget_versions":
        now = {key: current["row_state"][key] for key in ("version_id", "revision", "is_current", "is_deleted")}
        prior = {**{key: now[key] for key in ("version_id",)}, "revision": boundary,
                 "is_current": desired["is_current"], "is_deleted": desired["is_deleted"]}
        for action in history.actions:
            for effect in action["effects"]:
                if (effect["target"]["table"] != "cloud_project_budget_tabs"
                        or effect["target"]["keys"]["project_id"] != keys["project_id"]):
                    continue
                effect["related"] = [dict(now) if item == prior else item for item in effect["related"]]
    else:
        now = {key: current["row_state"][key] for key in ("project_id", "revision", "is_deleted")}
        for action in history.actions:
            for effect in action["effects"]:
                if effect["target"]["table"] != "cloud_project_budget_versions" or len(effect["related"]) != 1:
                    continue
                prior = effect["related"][0]
                if (prior.get("revision") == boundary and prior.get("project_id") == now["project_id"]
                        and prior.get("is_deleted") == now["is_deleted"]):
                    effect["related"] = [dict(now)]


def budget_update_description(before, after, effects, project_names):
    changes = effects[0]["budget_delta"]
    old, new = before[0]["state"], after[0]["state"]
    label = " / ".join(project_names)
    cells = []
    for change in changes:
        path = change["path"]
        if len(path) != 4 or path[:2] != ["snapshot", "values"] or not all(type(index) is int for index in path[2:]):
            continue
        column, number = "", path[3] + 1
        while number:
            number, remainder = divmod(number - 1, 26)
            column = chr(65 + remainder) + column
        values = [str(change[side]["value"] if change[side]["present"] else "")[:60] for side in ("before", "after")]
        cells.append(f"{column}{path[2] + 1}: {values[0]} → {values[1]}")
        if len(cells) == 3:
            break
    detail = " · " + "; ".join(cells) if cells else ""
    return {"zh": f"项目预算 {label} · 编辑 {len(changes)} 项{detail} · 预算金额 {old['budget_amount']} → {new['budget_amount']}",
            "en": f"Project budget {label} · Edit {len(changes)} inputs{detail} · Budget {old['budget_amount']} → {new['budget_amount']}"}


def budget_tab_target(body):
    from .postgres_mutations import _canonical_project_id

    if body.entity_type != "project_budget_version" or body.operation not in {"soft_delete", "restore"}:
        return None
    return {"table": "cloud_project_budget_tabs", "keys": {"project_id": _canonical_project_id(body)},
            "fields": ["tab_alias", "tab_order", "is_deleted"], "value_field": "tab_alias"}


async def budget_versions_guard(cur, target, user):
    # All budget writers hold the project lock before revisions/versions.
    # Only identities and revisions are retained, never workbook contents.
    await cur.execute("select version_id,revision,is_current,is_deleted from cloud_project_budget_versions "
                      "where org_id=%s and project_id=%s order by version_id limit 1001",
                      (user.org_id, target["keys"]["project_id"]))
    versions = [dict(row) for row in await cur.fetchall()]
    if len(versions) > 1000:
        raise MutationRejected(409, "edit_history_capacity", "this project exceeds the supported budget-version history count")
    return versions


def budget_tab_inverse(body, effects, *, side):
    if budget_tab_target(body) is None:
        return None
    desired = effects[0][side]
    operation = "soft_delete" if not desired or desired["is_deleted"] else "restore"
    return body.model_copy(update={"operation": operation})
