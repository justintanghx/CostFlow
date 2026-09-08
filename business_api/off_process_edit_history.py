"""Explicit personal-history inputs for a cost and its payment children."""

import json
from copy import deepcopy

COST_FIELDS = (
    "project_id", "project_name", "cost_code", "amount", "cost_item", "cost_desc",
    "vendor_id", "payee", "pay_date", "include_in_dynamic",
)
PAYMENT_FIELDS = ("off_process_cost_id", "amount", "paid_at", "payee", "source_link", "idempotency_key")


def payment_identity(body):
    if body.operation != "upsert":
        return body.entity_id
    from costflow.services.off_process_cost import payment_id_for

    return payment_id_for(str(body.payload.get("off_process_cost_id") or ""),
                          str(body.payload.get("idempotency_key") or body.client_mutation_id or ""))


def off_process_target(body):
    from .postgres_mutations import _descriptor_field_key

    if body.entity_type not in {"off_process_cost", "off_process_payment"} or body.operation not in {"upsert", "delete", "restore"}:
        return None
    field = _descriptor_field_key(body)
    if body.entity_type == "off_process_payment":
        if field:
            return None  # The existing dialog saves the whole payment input.
        return {"table": "cloud_off_process_payments", "keys": {"payment_id": payment_identity(body)},
                "fields": [*PAYMENT_FIELDS, "raw_json", "is_deleted"], "value_field": "amount",
                "jsonb_fields": ["raw_json"]}
    if body.operation in {"delete", "restore"}:
        fields = ["is_deleted"]
    elif field == "contract_ids" and "new_value" in body.payload:
        return {"table": "cloud_off_process_cost", "keys": {"id": body.entity_id},
                "fields": ["raw_json", "is_deleted"], "value_field": "raw_json"}
    elif field in COST_FIELDS and "new_value" in body.payload:
        fields = [field, "is_deleted"]
    elif not field:
        fields = [*COST_FIELDS, "raw_json", "is_deleted"]
    else:
        return None
    return {"table": "cloud_off_process_cost", "keys": {"id": body.entity_id},
            "fields": fields, "value_field": field or "amount"}


def off_process_inverse(body, effects, *, side):
    if body.entity_type not in {"off_process_cost", "off_process_payment"}:
        return None
    from .postgres_mutations import _descriptor_field_key

    desired = effects[0][side]
    payload = deepcopy(body.payload)
    payload.pop("is_deleted", None)
    if desired is None or desired.get("is_deleted"):
        operation = "delete"
    elif body.operation in {"delete", "restore"}:
        operation = "restore"
    else:
        operation = "upsert"
        field = _descriptor_field_key(body)
        if field == "contract_ids":
            raw = desired.get("raw_json") or {}
            raw = json.loads(raw) if isinstance(raw, str) else raw
            payload["new_value"] = raw.get("contract_ids", [])
        elif field:
            payload["new_value"] = desired[field]
        else:
            payload.update({key: value for key, value in desired.items() if key not in {"raw_json", "is_deleted"}})
            if body.entity_type == "off_process_cost":
                raw = desired.get("raw_json") or {}
                raw = json.loads(raw) if isinstance(raw, str) else raw
                payload["contract_ids"] = raw.get("contract_ids", [])
    identity = body.entity_id
    if body.entity_type == "off_process_payment":
        identity = effects[0]["target"]["keys"]["payment_id"]
    return body.model_copy(update={"operation": operation, "entity_id": identity, "payload": payload})


async def payment_parent_guard(cur, body, row, user):
    parent_id = row.get("off_process_cost_id") or body.payload.get("off_process_cost_id")
    await cur.execute("select id,off_process_cost_id,project_id,revision,is_deleted from cloud_off_process_cost "
                      "where org_id=%s and off_process_cost_id=%s", (user.org_id, parent_id))
    from .edit_history_effects import _json_value

    parent = await cur.fetchone()
    return [{"parent": _json_value(dict(parent))}] if parent else []


async def rebase_off_process_relations(cur, history, original, effects, updated, *, side, user):
    """Bridge only an exact own parent/child boundary after a history move.

    Other users' payment changes and same-value revision changes remain
    conflicts. Undone child creation keeps a tombstone, never a physical delete.
    """
    if original.entity_type not in {"off_process_cost", "off_process_payment"}:
        return
    from .edit_history_effects import _json_value

    moved, current = effects[0], updated[0]
    boundary = moved[f"{side}_revision"]
    if original.entity_type == "off_process_payment":
        parent_id = current["row_state"].get("off_process_cost_id")
        await cur.execute("select id from cloud_off_process_cost where org_id=%s and off_process_cost_id=%s",
                          (user.org_id, parent_id))
        parent = await cur.fetchone()
        if not parent:
            return
        payment_id = moved["target"]["keys"]["payment_id"]
        now = _json_value({key: current["row_state"][key] for key in ("payment_id", "revision", "is_deleted")})
        prior = ({"payment_id": payment_id, "revision": boundary,
                  "is_deleted": moved[side]["is_deleted"] if moved[side] is not None else 1}
                 if moved[side] is not None or boundary else None)
        for action in history.actions:
            for effect in action["effects"]:
                if (effect["target"]["table"] == "cloud_off_process_cost"
                        and effect["target"]["keys"] == {"id": parent["id"]}):
                    related = effect["related"]
                    matching = next((item for item in related if item.get("payment_id") == payment_id), None)
                    if matching == prior:
                        # Each own child restores its own boundary. Other
                        # children remain untouched and the complete set is
                        # still checked before restoring the parent itself.
                        effect["related"] = sorted(
                            [deepcopy(item) for item in related if item.get("payment_id") != payment_id] + [deepcopy(now)],
                            key=lambda item: item["payment_id"],
                        )
    else:
        now = {key: current["row_state"][key] for key in ("id", "off_process_cost_id", "project_id", "revision", "is_deleted")}
        for action in history.actions:
            for effect in action["effects"]:
                if effect["target"]["table"] != "cloud_off_process_payments":
                    continue
                related = effect.get("related") or []
                if len(related) != 1 or not isinstance(related[0].get("parent"), dict):
                    continue
                prior = related[0]["parent"]
                if (prior.get("revision") == boundary
                        and {key: value for key, value in prior.items() if key != "revision"}
                        == {key: value for key, value in now.items() if key != "revision"}):
                    effect["related"] = [{"parent": deepcopy(now)}]
