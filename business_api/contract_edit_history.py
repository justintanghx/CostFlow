"""Contract inputs and cascades owned by one guarded personal edit."""

from copy import deepcopy

from .repository import MutationRejected

ORDINARY_IMPORT_HEADER_FIELDS = frozenset({
    "project_id", "contract_name", "vendor_name", "vendor_id", "contract_amount",
    "award_status", "signed_date", "contracting_method", "remark", "preview_url", "download_url",
})

CONTRACT_INPUTS = {
    "contract_ledger": ("cloud_contract_ledger", (
        "contract_no", "contract_name", "vendor_id", "vendor_name", "contract_amount", "signed_date",
        "remark", "project_id", "contract_kind", "contracting_method", "award_status", "preview_url", "download_url",
    )),
    "contract_ledger_line": ("cloud_contract_ledger_lines", (
        "contract_id", "scope_cost_code", "split_amount", "project_id",
    )),
}


def contract_target(body):
    from .postgres_mutations import _descriptor_field_key

    config = CONTRACT_INPUTS.get(body.entity_type)
    if config is None or body.operation not in {"upsert", "delete", "restore"}:
        return None
    field = _descriptor_field_key(body)
    table, fields = config
    if field and field not in fields:
        return None
    if field in ORDINARY_IMPORT_HEADER_FIELDS or body.entity_type == "contract_ledger_line":
        fields = (*fields, "raw_json")
    return {"table": table, "keys": {"id": body.entity_id}, "fields": [*fields, "is_deleted"],
            "value_field": field or ("contract_name" if body.entity_type == "contract_ledger" else "split_amount")}


async def contract_targets(cur, body, user):
    target = contract_target(body)
    if not target:
        return []
    result = [target]
    if body.entity_type == "contract_ledger" and body.operation in {"delete", "restore"}:
        # Include retained tombstones: restoring a parent must not revive lines
        # that the user had already removed before this parent deletion.
        await cur.execute("select id from cloud_contract_ledger_lines where org_id=%s and contract_id=%s order by id",
                          (user.org_id, body.entity_id))
        for row in await cur.fetchall():
            result.append(contract_target(body.model_copy(update={"entity_type": "contract_ledger_line", "entity_id": row["id"]})))
    return result


def contract_inverse(body, effects, *, side):
    from .postgres_mutations import _descriptor_field_key

    if body.entity_type not in CONTRACT_INPUTS:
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
            payload["new_value"] = desired[field]
        else:
            payload = {key: value for key, value in desired.items() if key != "is_deleted"}
    if desired:
        payload["project_id"] = desired["project_id"]
        payload.pop("project_name", None)
    return body.model_copy(update={"operation": operation, "payload": payload})


async def apply_contract_inverse(cur, body, user, effects, *, side):
    """Use retained OCC-aware handlers, including each line's exact deletion state."""
    from .postgres_mutations import _descriptor_field_key, apply_typed_mutation

    replay = contract_inverse(body, effects, side=side)
    desired = effects[0][side]
    if body.entity_type == "contract_ledger" and body.operation == "upsert" and replay.operation == "delete":
        await cur.execute("select 1 from cloud_contract_ledger_lines where org_id=%s and contract_id=%s and is_deleted=0 limit 1",
                          (user.org_id, body.entity_id))
        if await cur.fetchone():
            raise MutationRejected(409, "edit_history_conflict", "contract now has active lines; nothing was restored")
    if _descriptor_field_key(replay) == "project_id" and replay.operation == "upsert":
        await cur.execute("select project_name from cloud_project_master where org_id=%s and project_id=%s and is_deleted=0",
                          (user.org_id, desired["project_id"]))
        row = await cur.fetchone()
        if not row:
            raise MutationRejected(409, "edit_history_conflict", "the previous project is no longer available")
        replay = replay.model_copy(update={"payload": {**replay.payload, "new_value": row["project_name"]}})
    target = effects[0]["target"]
    if (desired is not None and "raw_json" not in target["fields"] and
            _descriptor_field_key(replay) in ORDINARY_IMPORT_HEADER_FIELDS):
        # Older history did not capture file evidence. Replaying it cannot
        # turn an old ambiguous value into a newly attested manual decision.
        await cur.execute("select raw_json from cloud_contract_ledger where org_id=%s and id=%s",
                          (user.org_id, body.entity_id))
        current = await cur.fetchone()
        if current is not None:
            target = {**target, "fields": [*target["fields"], "raw_json"]}
            desired = {**desired, "raw_json": current["raw_json"]}
    await apply_typed_mutation(cur, replay, user)
    if desired is not None:
        await restore_exact_contract_inputs(cur, target, desired, user)
    if body.entity_type == "contract_ledger" and replay.operation == "restore":
        for effect in effects[1:]:
            if effect[side] and effect[side].get("is_deleted"):
                line = replay.model_copy(update={"entity_type": "contract_ledger_line", "operation": "delete",
                                                "entity_id": effect["target"]["keys"]["id"],
                                                "payload": {"contract_id": body.entity_id,
                                                            "project_id": effect[side]["project_id"]}})
                await apply_typed_mutation(cur, line, user)
                await restore_exact_contract_inputs(cur, effect["target"], effect[side], user)
                await cur.execute("select id,revision from cloud_contract_ledger_lines where org_id=%s and id=%s",
                                  (user.org_id, line.entity_id))
                await publish_cascade_line_revisions(cur, await cur.fetchall())


async def publish_cascade_line_revisions(cur, rows, *, entity_type="contract_ledger_line"):
    """Cascades and imports invalidate retained editors as well as history."""
    if entity_type not in CONTRACT_INPUTS:
        raise ValueError("unsupported contract revision entity")
    rows = sorted(rows, key=lambda item: item["id"])
    if rows and len({row["id"] for row in rows}) == len(rows):
        # Imports contain thousands of distinct identities. One bounded batch
        # preserves the same per-entity revision rule without a network round
        # trip for every row. Keep legacy duplicate semantics below.
        for offset in range(0, len(rows), 256):
            selected = rows[offset:offset + 256]
            await cur.execute("""insert into business_revisions(entity_key,revision)
                select * from unnest(%s::text[],%s::bigint[])
                on conflict(entity_key) do update
                set revision=greatest(business_revisions.revision+1,excluded.revision),updated_at=now()""",
                ([f"{entity_type}:{row['id']}" for row in selected],
                 [row["revision"] for row in selected]))
        return
    for row in rows:
        await cur.execute("""insert into business_revisions(entity_key,revision) values(%s,%s)
            on conflict(entity_key) do update set revision=greatest(business_revisions.revision+1,excluded.revision),
            updated_at=now()""", (f"{entity_type}:{row['id']}", row["revision"]))


async def restore_exact_contract_inputs(cur, target, desired, user):
    """Preserve explicit empty/null input values after current typed validation."""
    from psycopg import sql

    from .edit_history_effects import _json_value

    fields = target["fields"]
    await cur.execute(sql.SQL("select {} from {} where org_id=%s and id=%s").format(
        sql.SQL(",").join(map(sql.Identifier, fields)), sql.Identifier(target["table"])),
        (user.org_id, target["keys"]["id"]))
    current = _json_value(dict(await cur.fetchone() or {}))
    changes = {key: desired[key] for key in fields if current.get(key) != desired.get(key)}
    if not changes:
        return
    # Retained PostgreSQL tables enforce strictly increasing physical versions
    # on every UPDATE. The public edit token remains the business revision.
    await cur.execute(sql.SQL("update {} set {},revision=revision+1,updated_at=now() where org_id=%s and id=%s").format(
        sql.Identifier(target["table"]), sql.SQL(",").join(sql.SQL("{}=%s").format(sql.Identifier(key)) for key in changes)),
        (*changes.values(), user.org_id, target["keys"]["id"]))


async def contract_project_scope(cur, body, user):
    """Read current and destination projects before locking any contract row."""
    from .postgres_mutations import _descriptor_field_key

    result = set()
    if body.entity_type == "contract_ledger":
        await cur.execute("select project_id from cloud_contract_ledger where org_id=%s and id=%s union "
                          "select project_id from cloud_contract_ledger_lines where org_id=%s and contract_id=%s",
                          (user.org_id, body.entity_id, user.org_id, body.entity_id))
    else:
        await cur.execute("select project_id from cloud_contract_ledger_lines where org_id=%s and id=%s union "
                          "select parent.project_id from cloud_contract_ledger parent where parent.org_id=%s and "
                          "(parent.id=%s or parent.id in(select contract_id from cloud_contract_ledger_lines where org_id=%s and id=%s))",
                          (user.org_id, body.entity_id, user.org_id, str(body.payload.get("contract_id") or ""), user.org_id, body.entity_id))
    result.update(str(row["project_id"]) for row in await cur.fetchall() if row["project_id"])
    if body.payload.get("project_id"):
        result.add(str(body.payload["project_id"]))
    project_name = (body.payload.get("new_value") if _descriptor_field_key(body) == "project_id"
                    else body.payload.get("project_name"))
    if project_name:
        await cur.execute("select project_id from cloud_project_master where org_id=%s and lower(btrim(project_name))=lower(btrim(%s)) and is_deleted=0",
                          (user.org_id, str(project_name)))
        result.update(str(row["project_id"]) for row in await cur.fetchall())
    return result


async def lock_contract_parents(cur, bodies, user):
    identities = {body.entity_id for body in bodies if body.entity_type == "contract_ledger"}
    lines = [body for body in bodies if body.entity_type == "contract_ledger_line"]
    if lines:
        identities.update(str(body.payload["contract_id"]) for body in lines if body.payload.get("contract_id"))
        await cur.execute("select distinct contract_id from cloud_contract_ledger_lines where org_id=%s and id=any(%s::text[])",
                          (user.org_id, [body.entity_id for body in lines]))
        identities.update(str(row["contract_id"]) for row in await cur.fetchall())
    for identity in sorted(identities):
        # Also covers creation, for which no parent row can yet be locked.
        await cur.execute("select pg_advisory_xact_lock(hashtextextended(%s,0))",
                          (f"costflow-contract:{user.org_id}:{identity}",))
        await cur.execute("select id from cloud_contract_ledger where org_id=%s and id=%s for update",
                          (user.org_id, identity))
        await cur.fetchone()


async def rebase_assignment_split_guard(cur, history, *, row_id, previous_revision, desired, user, extra_actions=()):
    """Bridge only the exact input revision restored by this user's own move."""
    from .edit_history_effects import read_effects
    from .models import MutationDryRunRequest

    candidates = [effect for action in (*history.actions, *extra_actions) for effect in action["effects"]
                  if effect["target"]["table"] == "cloud_contract_row_overrides"
                  and not effect["target"].get("split_assignment_guard")
                  and effect["target"]["keys"]["row_id"] == row_id]
    if not candidates:
        return
    body = MutationDryRunRequest(operation="upsert", entity_type="contract_row_override", entity_id=row_id,
                                 client_mutation_id="history-related-read")
    current = (await read_effects(cur, body, user))[0]["related"]
    expected = deepcopy(current)
    for row in expected:
        row["split_revision"] = previous_revision
        row["split_deleted"] = int(bool((desired or {}).get("is_deleted")))
    for effect in candidates:
        if effect["related"] == expected:
            effect["related"] = deepcopy(current)
