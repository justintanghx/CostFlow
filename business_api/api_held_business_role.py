"""Proof for holding one failed source role at its already published version.

A hold is neither an empty provider capture nor permission to import a new
source. It is valid only while the latest published membership for that role
still matches the active bindings. The final publisher repeats this check
under the organization writer gate.
"""

from __future__ import annotations

from psycopg import sql

from .api_business_source_sets import MAX_BYTES, ROLES
from .api_source_staging import digest, encoded

HOLDABLE_ROLES = frozenset({"sfh_budget"})
HOLD_MODE = "held_published_role"


async def prove_held_role(cur, *, org_id: str, source: str, expected: dict | None = None) -> dict:
    if source not in HOLDABLE_ROLES:
        raise ValueError("api_business_role_not_holdable")
    # Candidate calculations put private TEMP copies first in search_path.
    # Provenance must come from the durable published schema in both the
    # preview and the final transaction.
    schemas = (await (await cur.execute("select current_schemas(false) as names")).fetchone())["names"]
    durable = next((name for name in schemas if not name.startswith(("pg_temp", "pg_catalog"))), None)
    if durable is None:
        raise ValueError("api_held_role_durable_schema_missing")
    row = await (await cur.execute(
        sql.SQL("select batch_id::text as batch_id,prepared_payload,request_hash,result "
                "from {} where org_id=%s and state='published' "
                "order by created_at desc,batch_id desc limit 1").format(
                    sql.Identifier(durable, "business_api_atomic_batches"),
                ), (org_id,),
    )).fetchone()
    if not row or digest(row["prepared_payload"]) != row["request_hash"]:
        raise ValueError("api_held_role_has_no_published_source")
    members = row["result"].get("business_members")
    if not isinstance(members, list) or len(encoded(members)) > MAX_BYTES:
        raise ValueError("api_held_role_membership_unproven")
    receipt = await (await cur.execute(
        sql.SQL("select member_count,member_hash from {} "
                "where org_id=%s and batch_id=%s").format(
                    sql.Identifier(durable, "business_api_business_set_receipts"),
                ), (org_id, row["batch_id"]),
    )).fetchone()
    if (not receipt or receipt["member_count"] != len(members)
            or receipt["member_hash"] != digest(members)):
        raise ValueError("api_held_role_membership_unproven")
    selected = [member for member in members if
                isinstance(member, dict) and
                (member.get("origin") or {}).get("source") == source]
    if not selected or any(
        member.get("kind") != ROLES[source]
        or not isinstance((member.get("origin") or {}).get("hash"), str)
        or not isinstance(member.get("key"), str)
        for member in selected
    ):
        raise ValueError("api_held_role_has_no_published_source")
    active = await (await cur.execute(
        sql.SQL("select entity_type as kind,provider_key as key,source_origin as origin "
                "from {} where org_id=%s and source_active "
                "and source_origin->>'source'=%s order by entity_type,provider_key").format(
                    sql.Identifier(durable, "business_api_entity_bindings"),
                ), (org_id, source),
    )).fetchall()
    if active != selected:
        raise ValueError("api_held_role_current_membership_changed")
    prior_receipt = row["prepared_payload"].get("business_receipts", {}).get(source, {})
    prior_schema = prior_receipt.get("schema_before")
    if not isinstance(prior_schema, str) or len(prior_schema) != 64:
        raise ValueError("api_held_role_schema_unproven")
    proof = {
        "mode": HOLD_MODE,
        "held_from_batch": row["batch_id"],
        "held_member_count": len(selected),
        "held_member_hash": digest(selected),
        "held_schema_hash": prior_schema,
    }
    if expected is not None and proof != expected:
        raise ValueError("api_held_role_current_membership_changed")
    return proof


async def prove_held_receipts(pool, *, org_id: str, receipts: dict) -> None:
    holds = {source: {key: info[key] for key in (
        "mode", "held_from_batch", "held_member_count", "held_member_hash",
        "held_schema_hash",
    )} for source, info in receipts.items() if info.get("mode") == HOLD_MODE}
    if holds:
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                for source, proof in holds.items():
                    await prove_held_role(cur, org_id=org_id, source=source, expected=proof)
