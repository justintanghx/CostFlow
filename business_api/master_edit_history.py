"""Explicit editable master inputs and typed inverses; raw imported rows are excluded."""

from copy import deepcopy

MASTER_INPUTS = {
    "worker_master": ("cloud_worker_master", "id", {
        "worker_name": "worker_name", "labor_trade": "labor_trade", "day_rate": "day_rate",
        "hour_rate": "hour_rate", "scope_cost_code": "scope_cost_code", "recognized_name": "recognized_name",
    }),
    "vendor_master": ("cloud_vendor_master", "vendor_id", {
        "supplier_name": "vendor_name", "vendor_id": "vendor_number", "vendor_scope_of_work": "scope_of_work",
        "vendor_scope_cost_codes": "scope_cost_codes",
    }),
    "project_master": ("cloud_project_master", "project_id", {
        "project_info_project_name": "project_name", "project_info_project_id": "project_number",
        "project_info_is_sub_row": "is_sub_row",
    }),
    "cost_code_dict": ("cloud_cost_code_dict", "code", {
        "description": "description", "desc_zh": "desc_zh", "scope_en": "scope_en", "scope_zh": "scope_zh",
    }),
}


def master_target(body):
    from .postgres_mutations import _descriptor_field_key

    config = MASTER_INPUTS.get(body.entity_type)
    if config is None or body.operation not in {"upsert", "delete", "restore"}:
        return None
    table, identity, fields = config
    field = _descriptor_field_key(body)
    if field and field not in fields:
        return None
    target = {"table": table, "keys": {identity: body.entity_id},
              "fields": [*fields.values(), "is_deleted"],
              "value_field": fields.get(field, next(iter(fields.values())))}
    if body.entity_type == "worker_master":
        target["json_fields"] = {"recognized_name": "raw_json"}
    if body.entity_type == "vendor_master":
        target["fields"].append("scope_codes_manual")
    if body.entity_type == "project_master":
        target["fields"].append("sub_row_inputs")
    if body.entity_type == "cost_code_dict":
        target["fields"] += ["level", "sort_index", "source"]
    return target


def project_master_inputs(row):
    """Keep presence and legacy parent encoding, without saving imported JSON."""
    import json

    from .postgres_read_models import _project_is_sub_row

    raw = row.get("raw_json") or {}
    if isinstance(raw, str):
        raw = json.loads(raw)
    row["is_sub_row"] = _project_is_sub_row({"project_raw_json": raw})
    row["sub_row_inputs"] = {key: raw[key] for key in ("is_sub_row", "parent_id") if key in raw}


async def restore_project_master_inputs(cur, body, user, effects, *, side):
    """The typed mutation already validated names, permissions and tombstones."""
    from psycopg.types.json import Jsonb

    desired = effects[0][side]
    if desired is None:
        return  # Typed delete retains the created row and its audit revision.
    await cur.execute(
        """update cloud_project_master set project_name=%s,project_number=%s,
        is_deleted=%s,deleted_at=case when %s then now() else null end,
        raw_json=(coalesce(raw_json,'{}'::jsonb) - 'is_sub_row' - 'parent_id') || %s
        where org_id=%s and project_id=%s""",
        (desired["project_name"], desired["project_number"], desired["is_deleted"],
         bool(desired["is_deleted"]), Jsonb(desired["sub_row_inputs"]), user.org_id, body.entity_id),
    )


def master_inverse(body, effects, *, side):
    """A new row is undone by a typed tombstone, never by deleting audit history."""
    from .postgres_mutations import _descriptor_field_key

    if body.entity_type not in MASTER_INPUTS:
        return None
    desired = effects[0][side]
    payload = deepcopy(body.payload)
    if desired is None or desired.get("is_deleted"):
        operation = "delete"
    elif body.operation in {"delete", "restore"}:
        operation = "restore"
    else:
        operation = "upsert"
        field = _descriptor_field_key(body)
        if field:
            payload["new_value"] = desired[MASTER_INPUTS[body.entity_type][2][field]]
        else:
            payload.update({key: value for key, value in desired.items() if key != "is_deleted"})
    return body.model_copy(update={"operation": operation, "payload": payload})


async def prepare_master_inverse(cur, body, user, effects, *, side):
    """Revive a guarded tombstone before editing its retained input values."""
    from psycopg import sql

    from .postgres_mutations import _descriptor_field_key, apply_typed_mutation

    if body.entity_type not in MASTER_INPUTS or body.operation != "upsert":
        return
    if not _descriptor_field_key(body):
        # Full worker/dictionary upserts already revive their retained row.
        # Advancing twice here would disagree with the one business revision.
        return
    desired = effects[0][side]
    if not desired or desired.get("is_deleted"):
        return
    table, key, _fields = MASTER_INPUTS[body.entity_type]
    await cur.execute(sql.SQL("select is_deleted from {} where org_id=%s and {}=%s").format(
        sql.Identifier(table), sql.Identifier(key)), (user.org_id, body.entity_id))
    current = await cur.fetchone()
    if current and current["is_deleted"]:
        await apply_typed_mutation(cur, body.model_copy(update={"operation": "restore"}), user)


async def master_label(cur, body, user):
    from psycopg import sql

    config = MASTER_INPUTS.get(body.entity_type)
    if not config:
        return None
    table, identity, fields = config
    labels = {"worker_master": ("工人", "Worker"), "vendor_master": ("供应商", "Supplier"),
              "project_master": ("项目", "Project"), "cost_code_dict": ("科目", "Cost code")}
    label_field = next(iter(fields.values()))
    await cur.execute(sql.SQL("select {} as label from {} where org_id=%s and {}=%s").format(
        sql.Identifier(label_field), sql.Identifier(table), sql.Identifier(identity)), (user.org_id, body.entity_id))
    label = str((await cur.fetchone() or {}).get("label") or body.entity_id)
    if body.entity_type == "cost_code_dict" and label != body.entity_id:
        label = f"{body.entity_id} · {label}"
    return tuple(f"{prefix} {label}" for prefix in labels[body.entity_type])
