"""Personal split creation/deletion restores guarded inputs through tombstones."""

from copy import deepcopy

from .repository import MutationRejected
from .split_edit_inputs import SPLIT_INPUT_FIELDS
from .split_structure import advance_split_structure, publish_split_child_revisions, split_subtree


def structure_target(body):
    if body.entity_type != "split_row" or body.operation not in {"insert", "delete", "restore"}:
        return None
    target = {"table": "split_rows", "keys": {"row_id": body.entity_id}, "fields": list(SPLIT_INPUT_FIELDS),
              "value_field": "split_amount", "split_structure": True}
    if body.operation == "insert":
        target.update(split_creation=True, record_id=int(body.payload.get("record_id") or -1))
        target["fields"].extend(("record_id", "record_key", "parent_row_id", "level", "sort_order"))
    return target


async def structure_targets(cur, body, user):
    root = structure_target(body)
    if root is None:
        return []
    rows = [] if root.get("split_creation") else await split_subtree(cur, body.entity_id, org_id=user.org_id)
    result = [root]
    for row in rows:
        if row["row_id"] != body.entity_id:
            result.append({**root, "keys": {"row_id": row["row_id"]}, "split_descendant": True})
    # Assigning a contract later must block hiding its row through old history.
    # These are guards only; structural restoration never changes assignments.
    result.extend({"table": "cloud_contract_row_overrides", "keys": dict(target["keys"]),
                   "fields": ["contract_ids_json", "is_deleted"], "value_field": "contract_ids_json",
                   "split_assignment_guard": True} for target in tuple(result))
    return result


async def read_structure_rows(cur, targets, user, *, lock=False):
    """Two bounded input reads; never fetch large raw source payloads per row."""
    from psycopg import sql

    result = {}
    for table in ("split_rows", "cloud_contract_row_overrides"):
        selected = [target for target in targets if target["table"] == table]
        if not selected:
            continue
        fields = sorted({"row_id", "revision"} | {field for target in selected for field in target["fields"]})
        if table == "split_rows":
            # Field-edit history also guards the persisted override inputs when
            # rebasing through our own structural delete/restore operations.
            fields = sorted(set(fields) | {"record_id", "record_key", "parent_row_id", "level", "sort_order",
                                          "leaf_overrides_json"})
        await cur.execute(sql.SQL("select {} from {} where org_id=%s and row_id=any(%s::text[]) order by row_id{}").format(
            sql.SQL(",").join(map(sql.Identifier, fields)), sql.Identifier(table), sql.SQL(" for update" if lock else "")),
            (user.org_id, [target["keys"]["row_id"] for target in selected]))
        result[table] = {row["row_id"]: dict(row) for row in await cur.fetchall()}
    return result


def structure_inverse(body, effects, *, side):
    if structure_target(body) is None:
        return None
    desired = effects[0][side]
    project = (desired or effects[0]["after"])["recognized_project_id"]
    return body.model_copy(update={"operation": "delete" if desired is None or desired["is_deleted"] else "restore", "field_key": "",
        "payload": {"recognized_project_id": project}})


async def apply_structure_inverse(cur, body, user, effects, *, side):
    from .postgres_mutations import apply_typed_mutation

    replay = structure_inverse(body, effects, side=side)
    await apply_typed_mutation(cur, replay, user)
    children = [effect for effect in effects[1:] if effect["target"]["table"] == "split_rows"]
    if not children:
        return
    await cur.execute("select row_id,record_id,is_deleted from split_rows where org_id=%s and row_id=any(%s::text[])",
                      (user.org_id, [effect["target"]["keys"]["row_id"] for effect in children]))
    current = {row["row_id"]: row for row in await cur.fetchall()}
    restore = []
    for effect in children:
        row = current.get(effect["target"]["keys"]["row_id"])
        if row is None or effect[side]["is_deleted"] and not row["is_deleted"]:
            raise MutationRejected(409, "edit_history_conflict", "split deletion flags could not be restored exactly")
        if not effect[side]["is_deleted"] and row["is_deleted"]:
            restore.append(row["row_id"])
    if restore:
        # The root typed operation validated the entire guarded subtree and
        # project scope. Its explicit inverse restores only previously active
        # children; no recognized, monetary or raw source field is replayed.
        await cur.execute("""update split_rows set is_deleted=0,deleted_at=null,
            updated_at=extract(epoch from now()),revision=revision+1 where org_id=%s and row_id=any(%s::text[])
            returning row_id,revision""", (user.org_id, restore))
        await publish_split_child_revisions(cur, await cur.fetchall(), root_id=body.entity_id)
        await advance_split_structure(cur, current[restore[0]]["record_id"], org_id=user.org_id)


def rebase_structure_relations(history, effects, updated, *, side):
    """Bridge only the exact own topology/version boundary being restored."""
    for effect, row in zip(effects, updated, strict=True):
        if not effect["target"].get("split_structure") or effect["target"].get("split_descendant"):
            continue
        previous = effect[f"{side}_related"][0]["split_structure"]
        current = row["related"][0]["split_structure"]
        if (previous["record_id"], previous["topology"]) != (current["record_id"], current["topology"]):
            raise MutationRejected(409, "edit_history_conflict", "split topology could not be restored exactly")
        for action in history.actions:
            for candidate in action["effects"]:
                for key in ("related", "before_related", "after_related"):
                    for relation in candidate.get(key, ()):
                        if relation.get("split_structure") == previous:
                            relation["split_structure"] = deepcopy(current)


async def structure_description(cur, body, before, after, user, project_names):
    await cur.execute("""select distinct source.request_no from source_transactions source where source.org_id=%s
        and source.record_key in(select record_key from split_rows where org_id=%s and row_id=%s)""",
        (user.org_id, user.org_id, body.entity_id))
    numbers = [str(row["request_no"]) for row in await cur.fetchall() if row["request_no"]]
    count = sum(old["state"] != new["state"] for old, new in zip(before, after, strict=True)
                if old["target"]["table"] == "split_rows")
    prefix = " / ".join(project_names)
    number = " / ".join(numbers)
    zh, en = {"insert": ("新增", "Add"), "delete": ("删除", "Delete"), "restore": ("恢复", "Restore")}[body.operation]
    return {"zh": f"{prefix} · 流程 {number} · {zh}拆分行 {count} 项",
            "en": f"{prefix} · Flow {number} · {en} {count} split rows"}
