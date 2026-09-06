"""Budget version selection changes identity, never workbook contents."""

from copy import deepcopy


def selection_inverse(body, effects, *, side):
    if body.entity_type != "project_budget_version" or body.operation != "set_current":
        return None
    return body.model_copy(update={"payload": {"project_id": effects[0]["target"]["keys"]["project_id"],
                                                "version_id": effects[0][side]["current_version_id"]}})


def bridge_version_token(history, project_id, prior, current):
    from .budget_move_history import bridge_move_version

    bridge_move_version(history, project_id, prior, current)
    for action in history.actions:
        for effect in action["effects"]:
            if (effect["target"]["table"] != "cloud_project_budget_tabs"
                    or effect["target"]["keys"]["project_id"] != project_id):
                continue
            for key in ("related", "before_versions", "after_versions"):
                if key in effect:
                    effect[key] = [dict(current) if token == prior else token for token in effect[key]]


async def rebase_selection_versions(cur, history, body, effects, updated, *, side, user):
    if (body.entity_type != "project_budget_version" or body.operation == "rename" or not effects
            or effects[0]["target"]["table"] != "cloud_project_budget_tabs"):
        return
    from .budget_edit_history import budget_update_target, prepare_budget_inputs
    from .edit_history_effects import _json_value

    moved, now = effects[0], updated[0]
    project_id = moved["target"]["keys"]["project_id"]
    current = {row["version_id"]: row for row in now["related"]}
    input_ids = {effect["target"]["keys"].get("version_id") for action in history.actions for effect in action["effects"]
                 if effect["target"]["table"] == "cloud_project_budget_versions"
                 and effect["target"]["keys"].get("project_id") == project_id}
    for prior in moved[f"{side}_versions"]:
        token = current.get(prior["version_id"])
        if token is None or token == prior:
            continue
        if prior["version_id"] not in input_ids:
            bridge_version_token(history, project_id, prior, token)
            continue
        # Only versions actually affected by this selection are fetched. Old
        # workbook histories remain bounded metadata rather than copied sheets.
        await cur.execute("select * from cloud_project_budget_versions where org_id=%s and project_id=%s and version_id=%s",
                          (user.org_id, project_id, prior["version_id"]))
        row = dict(await cur.fetchone())
        prepare_budget_inputs(row)
        row = _json_value(row)
        target = budget_update_target(body.model_copy(update={"operation": "update_current"}))
        target["keys"]["version_id"] = prior["version_id"]
        history.rebase_guard(target=target, previous_revision=prior["revision"], revision=row["revision"],
                             state={key: row[key] for key in target["fields"]}, row_state=row, related=None)
        bridge_version_token(history, project_id, prior, token)
    if "guard_revision" in moved:
        moved[f"{side}_versions"] = deepcopy(now["related"])


async def selection_description(cur, before, after, user, project_names):
    project_id = after[0]["target"]["keys"]["project_id"]
    versions = [rows[0]["state"]["current_version_id"] for rows in (before, after)]
    await cur.execute("select version_id,source_sheet_name,imported_at,budget_amount from cloud_project_budget_versions "
                      "where org_id=%s and project_id=%s and version_id=any(%s::text[])", (user.org_id, project_id, versions))
    labels = {row["version_id"]: " / ".join(str(row[key]) for key in ("source_sheet_name", "imported_at", "budget_amount") if row[key] is not None)
              for row in await cur.fetchall()}
    old, new = (labels.get(version) or version for version in versions)
    project = " / ".join(project_names)
    return {"zh": f"项目预算 {project} · 切换当前版本 · {old} → {new}",
            "en": f"Project budget {project} · Change current version · {old} → {new}"}
