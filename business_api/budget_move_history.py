"""Move a budget between guarded projects without retaining workbook copies."""

from copy import deepcopy

from .repository import MutationRejected


def move_targets(body):
    if body.entity_type != "project_budget_version" or body.operation != "rename":
        return []
    from .postgres_mutations import _canonical_project_id

    source = _canonical_project_id(body)
    destination = str(body.payload.get("new_project_id") or "").strip()
    if not destination or destination == source:
        raise MutationRejected(400, "invalid_target_project", "target project must differ from source project")
    return [{"table": "cloud_project_budget_tabs", "keys": {"project_id": project},
             "fields": ["tab_alias", "tab_order", "is_deleted"], "value_field": "tab_alias", "budget_move": True}
            for project in (source, destination)]


async def move_relations(cur, target, user, *, exists):
    from .budget_edit_history import budget_versions_guard

    project = target["keys"]["project_id"]
    versions = await budget_versions_guard(cur, target, user)
    await cur.execute("select id,revision,is_deleted from cloud_budget_rows where org_id=%s and project_id=%s order by id limit 4001",
                      (user.org_id, project))
    rows = [dict(row) for row in await cur.fetchall()]
    if len(rows) > 4000:
        raise MutationRejected(409, "edit_history_capacity", "budget move exceeds the supported detail count")
    absent_revision = None
    if not exists:
        await cur.execute("select revision from business_revisions where entity_key=%s", (f"project_budget_version:{project}",))
        token = await cur.fetchone()
        absent_revision = token["revision"] if token else 0
    return [{"budget_move": {"versions": versions, "rows": rows, "absent_revision": absent_revision}}]


def move_inverse(body, effects, *, side):
    if not move_targets(body):
        return None
    destinations = [effect for effect in effects if effect[side] is not None]
    if len(destinations) != 1:
        raise MutationRejected(409, "edit_history_conflict", "budget move identity is inconsistent")
    destination = destinations[0]
    project = destination["target"]["keys"]["project_id"]
    source = next(effect["target"]["keys"]["project_id"] for effect in effects if effect is not destination)
    guard = destination["related"][0]["budget_move"]["absent_revision"]
    if guard is None:
        raise MutationRejected(409, "edit_history_conflict", "the destination budget is no longer empty")
    return body.model_copy(update={"entity_id": source, "payload": {
        "project_id": source, "new_project_id": project, "new_alias": destination[side]["tab_alias"]},
        "guard_revisions": {f"project_budget_version:{project}": guard}})


def bridge_move_version(history, project_id, prior, current):
    for action in history.actions:
        for effect in action["effects"]:
            if not effect["target"].get("budget_move") or effect["target"]["keys"]["project_id"] != project_id:
                continue
            for key in ("related", "before_versions", "after_versions"):
                for relation in effect.get(key, ()):
                    move = relation.get("budget_move")
                    if move:
                        move["versions"] = [dict(current) if token == prior else token for token in move["versions"]]


async def apply_move_inverse(cur, body, user, effects, *, side):
    from .postgres_mutations import apply_typed_mutation

    replay = move_inverse(body, effects, side=side)
    await apply_typed_mutation(cur, replay, user)
    # A legacy alias may be SQL NULL or have surrounding whitespace. Restoring
    # that input is different from a new typed alias (which trims user input).
    await cur.execute("update cloud_project_budget_tabs set tab_alias=%s where org_id=%s and project_id=%s",
                      (replay.payload["new_alias"], user.org_id, replay.payload["new_project_id"]))


async def rebase_move_relations(cur, history, original, effects, updated, *, side, user):
    if not move_targets(original):
        return
    from .budget_edit_history import rebase_budget_relations
    from .budget_selection_history import rebase_selection_versions

    def identities(scope):
        return {key: [{field: value for field, value in row.items() if field != "revision"} for row in scope[key]]
                for key in ("versions", "rows")}

    for effect, now in zip(effects, updated, strict=True):
        previous = effect[f"{side}_versions"][0]["budget_move"]
        current = now["related"][0]["budget_move"]
        if identities(previous) != identities(current) or effect[side] != now["state"]:
            raise MutationRejected(409, "edit_history_conflict", "budget move could not restore its exact identities")
        for action in history.actions:
            for candidate in action["effects"]:
                if candidate["target"] != effect["target"]:
                    continue
                for key in ("related", "before_versions", "after_versions"):
                    for relation in candidate.get(key, ()):
                        if relation.get("budget_move") == previous:
                            relation["budget_move"] = deepcopy(current)
        if now["state"] is not None:
            # Reuse exact version/tab bridging after our own move. Only versions
            # touched by active history are read as inputs by the existing seam.
            boundary = {**effect, f"{side}_versions": previous["versions"]}
            flat = {**now, "related": current["versions"]}
            project = now["target"]["keys"]["project_id"]
            command = original.model_copy(update={"operation": "set_current", "entity_id": project,
                                                  "payload": {"project_id": project}})
            rebase_budget_relations(history, command, [boundary], [flat], side=side)
            await rebase_selection_versions(cur, history, command, [boundary], [flat], side=side, user=user)
