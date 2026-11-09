"""Stable provider bindings and explicit manual ownership for existing entities."""

from __future__ import annotations

import json
import uuid
from decimal import Decimal

from psycopg import sql
from psycopg.types.json import Jsonb

from costflow.integrations.lark_business_mapping import name_key

from .api_source_staging import digest

ENTITY_TABLES = {
    "project_master": ("cloud_project_master", "project_id", ("project_name", "project_number")),
    "vendor_master": (
        "cloud_vendor_master",
        "vendor_id",
        ("vendor_name", "vendor_number", "scope_of_work"),
    ),
    "contract_ledger": (
        "cloud_contract_ledger",
        "id",
        (
            "contract_name",
            "vendor_id",
            "vendor_name",
            "contract_amount",
            "signed_date",
            "remark",
            "project_id",
            "contracting_method",
            "award_status",
            "preview_url",
            "download_url",
        ),
    ),
}


def json_values(values):
    # PostgreSQL numeric/text values use one stable JSON-compatible representation.
    result = json.loads(json.dumps(values, default=str))
    if result.get("contract_amount") is not None:
        number = Decimal(str(result["contract_amount"]))
        if not number.is_finite():
            raise ValueError("api_contract_amount_invalid")
        text = format(number, "f")
        result["contract_amount"] = text.rstrip("0").rstrip(".") if "." in text else text
    return result


async def binding_table_available(cur):
    await cur.execute("select to_regclass('business_api_entity_bindings') as relation")
    return (await cur.fetchone())["relation"] is not None


async def entity_values(cur, kind, entity_id):
    table, key, fields = ENTITY_TABLES[kind]
    await cur.execute(
        sql.SQL("select {} from {} where org_id='local' and {}=%s for update").format(
            sql.SQL(",").join(map(sql.Identifier, (*fields, "revision", "is_deleted"))),
            sql.Identifier(table),
            sql.Identifier(key),
        ),
        (entity_id,),
    )
    row = await cur.fetchone()
    return json_values(dict(row)) if row is not None else None


async def bind_source_entity(cur, *, kind, identity, values, adoption=None):
    """Bind by explicit source identity; optional reviewed adoption keeps old IDs/FKs.

    No matching by amount/name/date is attempted. Adoption requires an exact
    existing row revision and declared baseline source values. Differing existing
    values are conservatively retained as manual ownership.
    """
    if (
        kind not in ENTITY_TABLES
        or not isinstance(identity, (list, tuple))
        or not identity
        or any(not isinstance(v, str) or not v for v in identity)
    ):
        raise ValueError("api_entity_identity_invalid")
    values = json_values(values)
    allowed = set(ENTITY_TABLES[kind][2])
    if not values or not set(values) <= allowed:
        raise ValueError("api_entity_fields_invalid")
    key = digest(identity)
    await cur.execute(
        "select * from business_api_entity_bindings where org_id='local' and entity_type=%s and provider_key=%s for update",
        (kind, key),
    )
    binding = await cur.fetchone()
    if binding:
        entity_id = binding["entity_id"]
        existing = await entity_values(cur, kind, entity_id)
        if (existing and existing["is_deleted"] and not binding["source_active"]
                and not binding["manual_values"] and existing["revision"] == binding["suspended_revision"]):
            table, id_column, _ = ENTITY_TABLES[kind]
            await cur.execute(sql.SQL(
                "update {} set is_deleted=0,deleted_at=null,revision=revision+1 where org_id='local' and {}=%s"
            ).format(sql.Identifier(table), sql.Identifier(id_column)), (entity_id,))
            existing = await entity_values(cur, kind, entity_id)
        if not existing or existing["is_deleted"]:
            raise ValueError("api_entity_deleted_or_missing")
        manual = dict(binding["manual_values"])
        # Catch retained writers predating explicit ownership tracking, too.
        for field, previous in binding["effective_values"].items():
            if existing.get(field) != previous:
                manual[field] = existing.get(field)
        source = dict(binding["source_values"]) | values
        effective = source | manual
        aliases = list(binding["aliases"])
        if kind in {"project_master", "vendor_master"}:
            name_field = "project_name" if kind == "project_master" else "vendor_name"
            for name in (binding["source_values"].get(name_field), source.get(name_field)):
                if name and name not in aliases:
                    aliases.append(name)
        for name_field in ("project_name", "vendor_name"):
            for name in (existing.get(name_field), effective.get(name_field)):
                if name and name not in aliases:
                    aliases.append(name)
    else:
        existing = None
        # New provider identities are deterministic across rollback-only preview
        # and final publication. Existing bindings/adoptions retain their IDs.
        entity_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"costflow:local:{kind}:{key}"))
        source, manual, aliases = (
            values,
            {},
            [values[field] for field in ("project_name", "vendor_name") if values.get(field)],
        )
        if adoption:
            entity_id = adoption["entity_id"]
            existing = await entity_values(cur, kind, entity_id)
            if (
                not existing
                or existing["is_deleted"]
                or existing["revision"] != adoption["revision"]
            ):
                raise ValueError("api_adoption_revision_changed")
            baseline = json_values(adoption["source_values"])
            if set(baseline) != set(values):
                raise ValueError("api_adoption_baseline_incomplete")
            manual = {
                field: existing[field] for field in values if existing[field] != baseline[field]
            }
        effective = source | manual
        await cur.execute(
            "insert into business_api_entity_bindings(org_id,entity_type,provider_key,provider_identity,entity_id,api_created) values('local',%s,%s,%s,%s,%s)",
            (kind, key, Jsonb(identity), entity_id, not bool(adoption)),
        )
    effective = (
        {key: value for key, value in (existing or {}).items() if key in allowed} | source | manual
    )
    changed = (existing is None or any(
        existing.get(field) != value for field, value in effective.items()
    ) or (kind == "project_master" and aliases != list((binding or {}).get("aliases", []))))
    await cur.execute(
        "update business_api_entity_bindings set source_values=%s,manual_values=%s,aliases=%s,revision=revision+1,source_active=true,suspended_by=null,suspended_revision=null "
        "where org_id='local' and entity_type=%s and provider_key=%s",
        (Jsonb(source), Jsonb(manual), Jsonb(aliases), kind, key),
    )
    return entity_id, effective, changed


async def inspect_project_source_identity(cur, *, identity, values, scope_key, lock=False):
    """Read the original exact legacy upgrade contract without changing a binding."""
    if (not isinstance(identity, (list, tuple)) or len(identity) != 5
            or not isinstance(identity[4], str) or not identity[4].startswith("project-id:")):
        raise ValueError("api_project_identity_upgrade_invalid")
    key = digest(identity)
    legacy = [*identity[:4], "name:" + name_key(values["project_name"])]
    legacy_key = digest(legacy)
    await cur.execute(
        "select * from business_api_entity_bindings where org_id='local' "
        "and entity_type='project_master' and provider_key=any(%s::text[]) "
        "order by provider_key"+(" for update" if lock else ""), ([key, legacy_key],))
    found = {row["provider_key"]: row for row in await cur.fetchall()}
    if key in found:
        if (found[key]["provider_identity"] != list(identity) or legacy_key in found):
            raise ValueError("api_project_identity_upgrade_conflict")
        return None
    previous = found.get(legacy_key)
    if previous is None:
        return None  # A genuinely new provider ID still uses the existing creation path.
    origin = previous["source_origin"] or {}
    if (previous["provider_identity"] != legacy or not previous["source_active"]
            or origin.get("directory_scope") != scope_key
            or name_key(previous["source_values"].get("project_name", "")) != name_key(values["project_name"])):
        raise ValueError("api_project_identity_upgrade_unverified")
    existing = await entity_values(cur, "project_master", previous["entity_id"])
    if not existing or existing["is_deleted"]:
        raise ValueError("api_project_identity_upgrade_entity_unavailable")
    return previous

async def upgrade_project_source_identity(
    cur, *, identity, values, scope_key, batch_id, source_version
):
    """Rekey one exact legacy binding in-place, preserving its entity and ownership.

    This is the one-time v1->v2 directory transition. The captured source name
    must exactly identify the old provider name key within the same namespace
    and directory scope; no effective/manual name or fuzzy match is used.
    """
    previous = await inspect_project_source_identity(
        cur,identity=identity,values=values,scope_key=scope_key,lock=True)
    if previous is None:
        return False
    key=digest(identity)
    legacy=[*identity[:4],"name:"+name_key(values["project_name"])]
    legacy_key=digest(legacy)
    origin=previous["source_origin"] or {}
    proof = {"protocol": "api.project.identity-upgrade.v1",
             "from_provider_key": legacy_key, "from_provider_identity": legacy,
             "from_binding_revision": previous["revision"],
             "from_source_batch": origin.get("batch_id"),
             "to_provider_key": key, "source_capture_batch": str(batch_id),
             "source_capture_version": source_version}
    await cur.execute(
        "update business_api_entity_bindings set provider_key=%s,provider_identity=%s,"
        "revision=revision+1,source_origin=%s where org_id='local' "
        "and entity_type='project_master' and provider_key=%s and revision=%s",
        (key, Jsonb(list(identity)), Jsonb(origin | {"identity_upgrade": proof}),
         legacy_key, previous["revision"]))
    if cur.rowcount != 1:
        raise ValueError("api_project_identity_upgrade_revision_changed")
    return True



async def seal_effective_entity(cur, kind, entity_id, *, expected):
    current = await entity_values(cur, kind, entity_id)
    if current is None:
        raise ValueError("api_entity_write_missing")
    if any(current.get(field) != value for field, value in json_values(expected).items()):
        raise ValueError("api_entity_readback_mismatch")
    values = {key: value for key, value in current.items() if key not in {"revision", "is_deleted"}}
    await cur.execute(
        "update business_api_entity_bindings set effective_values=%s where org_id='local' and entity_type=%s and entity_id=%s",
        (Jsonb(values), kind, entity_id),
    )


async def record_manual_entity_edit(cur, body, user):
    """Observe existing typed edits even while the scheduler is disabled."""
    kind = body.entity_type
    if (
        kind not in ENTITY_TABLES
        or user.org_id != "local"
        or not await binding_table_available(cur)
    ):
        return
    await cur.execute(
        "select manual_values from business_api_entity_bindings where org_id=%s and entity_type=%s and entity_id=%s for update",
        (user.org_id, kind, body.entity_id),
    )
    binding = await cur.fetchone()
    if binding is None:
        return
    current = await entity_values(cur, kind, body.entity_id)
    if current is None:
        return
    from .postgres_mutations import _descriptor_field_key

    field = _descriptor_field_key(body)
    from .master_edit_history import MASTER_INPUTS

    if kind in MASTER_INPUTS:
        field = MASTER_INPUTS[kind][2].get(field, field)
    fields = {field} if field else set(body.payload)
    if body.operation in {"delete", "restore"}:
        fields.add("is_deleted")
    manual = dict(binding["manual_values"])
    for field in fields & set(current):
        if field != "revision":
            manual[field] = current[field]
    await cur.execute(
        "update business_api_entity_bindings set manual_values=%s,revision=revision+1 where org_id=%s and entity_type=%s and entity_id=%s",
        (Jsonb(manual), user.org_id, kind, body.entity_id),
    )


async def manual_ownership(cur, body, user):
    if body.entity_type not in ENTITY_TABLES or not await binding_table_available(cur):
        return None
    await cur.execute(
        "select manual_values from business_api_entity_bindings where org_id=%s and entity_type=%s and entity_id=%s",
        (user.org_id, body.entity_type, body.entity_id),
    )
    row = await cur.fetchone()
    return dict(row["manual_values"]) if row else None


async def restore_manual_ownership(cur, body, user, effects, side):
    if body.entity_type not in ENTITY_TABLES or not effects:
        return
    desired = effects[0][side] or {}
    if "_api_manual_values" not in desired:
        return
    current = await entity_values(cur, body.entity_type, body.entity_id)
    effective = {
        key: value
        for key, value in (current or {}).items()
        if key not in {"revision", "is_deleted"}
    }
    await cur.execute(
        "update business_api_entity_bindings set manual_values=%s,effective_values=%s,revision=revision+1 where org_id=%s and entity_type=%s and entity_id=%s",
        (
            Jsonb(desired["_api_manual_values"]),
            Jsonb(effective),
            user.org_id,
            body.entity_type,
            body.entity_id,
        ),
    )
