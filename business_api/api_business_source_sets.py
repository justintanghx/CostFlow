"""Actual published business membership via existing immutable input payloads."""

import hashlib

from psycopg.types.json import Jsonb

from .api_source_staging import digest, encoded

ROLES = {
    "project_master": "project_master",
    "vendor_master": "vendor_master",
    "budget_directory": "project_budget",
    "sfh_budget": "project_budget",
    "sfh_contracts": "contract_ledger",
    "adu_contracts": "contract_ledger",
}
MAX_BYTES = 2 * 1024 * 1024


def validate_budget_identities(sources):
    seen = set()
    for source in ("budget_directory", "sfh_budget"):
        for candidate in sources[source]:
            key = digest(candidate["identity"])
            if key in seen:
                raise ValueError("api_business_duplicate_source_identity")
            seen.add(key)


async def record_origins(cur, sources, batch_id, *, iter_rows=None):
    seen, rows = set(), []
    for source, kind in ROLES.items():
        if iter_rows is None:
            async def legacy_rows():
                for item in sources[source]:
                    yield item
            candidates = legacy_rows()
        else:
            candidates = iter_rows(source)
        index = 0
        async for candidate in candidates:
            origin_index = index
            index += 1
            key = digest(candidate["identity"])
            if (kind, key) in seen:
                continue
            seen.add((kind, key))
            if kind != "project_budget":
                await cur.execute(
                    "select source_values from business_api_entity_bindings where org_id='local' "
                    "and entity_type=%s and provider_key=%s",
                    (kind, key),
                )
                derived = (
                    {"project_id", "vendor_id", "vendor_name"}
                    if kind == "contract_ledger"
                    else set()
                )
                if (
                    not set((await cur.fetchone())["source_values"])
                    <= set(candidate["values"]) | derived
                ):
                    raise ValueError("api_business_partial_source_state_unproven")
            origin = {
                "batch_id": str(batch_id),
                "source": source,
                "index": origin_index,
                "hash": digest(candidate),
            }
            rows.append((Jsonb(origin), kind, key))
            if len(rows) == 500:
                await cur.executemany(
                    "update business_api_entity_bindings set source_origin=%s where org_id='local' "
                    "and entity_type=%s and provider_key=%s", rows,
                )
                rows.clear()
    if rows:
        await cur.executemany(
            "update business_api_entity_bindings set source_origin=%s where org_id='local' "
            "and entity_type=%s and provider_key=%s",
            rows,
        )


async def member_snapshot(cur):
    await cur.execute(
        "with body as (select coalesce(jsonb_agg(jsonb_build_object('kind',entity_type,'key',provider_key,"
        "'origin',source_origin) order by entity_type,provider_key),'[]'::jsonb) as members "
        "from business_api_entity_bindings where org_id='local' and source_active) "
        "select case when octet_length(members::text)<=%s then members end as members from body",
        (MAX_BYTES,),
    )
    members = (await cur.fetchone())["members"]
    if members is None:
        raise ValueError("api_business_source_set_byte_bound")
    return members


async def load_business_set(cur, batch_id):
    await cur.execute(
        "select prepared_payload,request_hash,result from business_api_atomic_batches "
        "where batch_id=%s and org_id='local' and state='published' "
        "and octet_length(prepared_payload::text)<=%s",
        (batch_id, MAX_BYTES),
    )
    target = await cur.fetchone()
    if not target or digest(target["prepared_payload"]) != target["request_hash"]:
        raise ValueError("api_compensation_target_changed")
    members = target["result"].get("business_members")
    if members is None or len(encoded(members)) > MAX_BYTES:
        raise ValueError("api_compensation_business_set_unproven")
    await cur.execute(
        "select member_count,member_hash from business_api_business_set_receipts "
        "where org_id='local' and batch_id=%s",
        (batch_id,),
    )
    receipt = await cur.fetchone()
    if (
        not receipt
        or receipt["member_count"] != len(members)
        or receipt["member_hash"] != digest(members)
    ):
        raise ValueError("api_compensation_business_set_changed")
    sources = {source: [] for source in ROLES}
    receipts = target["prepared_payload"]["business_receipts"]
    previous_id, previous = None, None
    # At most one bounded original payload plus the bounded composed payload is
    # resident. Never cache every nightly database/input version in memory.
    for member in sorted(members, key=lambda m: str((m.get("origin") or {}).get("batch_id", ""))):
        origin = member.get("origin")
        if (
            not origin
            or origin.get("source") not in ROLES
            or type(origin.get("index")) is not int
            or origin["index"] < 0
        ):
            raise ValueError("api_compensation_business_set_unproven")
        if origin["batch_id"] != previous_id:
            await cur.execute(
                "select prepared_payload,request_hash from business_api_atomic_batches "
                "where batch_id=%s and org_id='local' and state='published' "
                "and octet_length(prepared_payload::text)<=%s",
                (origin["batch_id"], MAX_BYTES),
            )
            previous = await cur.fetchone()
            if not previous or digest(previous["prepared_payload"]) != previous["request_hash"]:
                raise ValueError("api_compensation_business_origin_changed")
            previous_id = origin["batch_id"]
        source = origin["source"]
        try:
            candidate = previous["prepared_payload"]["business"][source][origin["index"]]
        except (KeyError, IndexError, TypeError):
            raise ValueError("api_compensation_business_origin_changed") from None
        if (
            ROLES[source] != member["kind"]
            or digest(candidate["identity"]) != member["key"]
            or digest(candidate) != origin["hash"]
        ):
            raise ValueError("api_compensation_business_origin_changed")
        if (
            previous["prepared_payload"]["mapper"] != target["prepared_payload"]["mapper"]
            or previous["prepared_payload"]["business_receipts"][source]["schema_before"]
            != receipts[source]["schema_before"]
        ):
            raise ValueError("api_compensation_business_schema_changed")
        sources[source].append(candidate)
        if len(encoded(sources)) > MAX_BYTES:
            raise ValueError("api_compensation_business_set_byte_bound")
    # This is an internal retained-set receipt, not an observed provider count,
    # API request, or fresh schema read. Original receipts remain hash-referenced.
    replay_receipts = {}
    for source, rows in sources.items():
        replay_receipts[source] = {
            "complete": True,
            "pages_expected": 1,
            "pages_received": 1,
            "provider_count": len(rows),
            "received_count": len(rows),
            "mapped_count": len(rows),
            "mapped_hash": digest(rows),
            "schema_before": receipts[source]["schema_before"],
            "schema_after": receipts[source]["schema_before"],
            "capture_hash": digest([str(batch_id), source, members]),
            "mode": "retained_business_set",
            "original_batch_id": str(batch_id),
            "member_root": digest(members),
        }
    return sources, replay_receipts, digest(members)


async def stage_retained_business_set(pool, batch_id, *, user):
    """Recompose old API source facts in pages; later manual overlays stay live.

    Membership is the original published set, not a fresh provider response.
    Each origin is checked against its immutable batch before staging. No
    historical budget grid or complete candidate set is materialized at once.
    """
    from .api_business_candidate_pages import ApiBusinessCandidatePages

    async with pool.connection() as conn:
        target = await (await conn.execute(
            "select prepared_payload,request_hash,result from business_api_atomic_batches "
            "where batch_id=%s and org_id=%s and state='published' "
            "and octet_length(prepared_payload::text)<=%s",
            (batch_id, user.org_id, MAX_BYTES),
        )).fetchone()
        if not target or digest(target["prepared_payload"]) != target["request_hash"]:
            raise ValueError("api_compensation_target_changed")
        members = target["result"].get("business_members")
        if members is None or len(encoded(members)) > MAX_BYTES:
            raise ValueError("api_compensation_business_set_unproven")
        receipt = await (await conn.execute(
            "select member_count,member_hash from business_api_business_set_receipts "
            "where org_id=%s and batch_id=%s", (user.org_id, batch_id),
        )).fetchone()
        if (not receipt or receipt["member_count"] != len(members)
                or receipt["member_hash"] != digest(members)):
            raise ValueError("api_compensation_business_set_changed")
    target_payload = target["prepared_payload"]
    target_receipts = target_payload["business_receipts"]
    member_root = digest(members)
    for member in members:
        origin = member.get("origin") if isinstance(member, dict) else None
        if (not isinstance(origin, dict) or origin.get("source") not in ROLES
                or member.get("kind") != ROLES[origin["source"]]
                or not isinstance(origin.get("batch_id"), str)
                or type(origin.get("index")) is not int or origin["index"] < 0):
            raise ValueError("api_compensation_business_set_unproven")
    stage = ApiBusinessCandidatePages(pool)
    set_id = await stage.begin(user=user, owner_claim=f"compensate:{batch_id}")
    receipts, snapshots = {}, {}
    previous_id, previous, previous_head, page_cache = None, None, None, {}
    try:
        for source in ROLES:
            selected = sorted(
                (member for member in members if (member.get("origin") or {}).get("source") == source),
                key=lambda member: (str(member["origin"]["batch_id"]), member["origin"]["index"]),
            )
            chunk, mapped, count = [], hashlib.sha256(b"["), 0
            for member in selected:
                origin = member["origin"]
                if origin["batch_id"] != previous_id:
                    async with pool.connection() as conn:
                        previous = await (await conn.execute(
                            "select prepared_payload,request_hash from business_api_atomic_batches "
                            "where batch_id=%s and org_id=%s and state='published' "
                            "and octet_length(prepared_payload::text)<=%s",
                            (origin["batch_id"], user.org_id, MAX_BYTES),
                        )).fetchone()
                    if (not previous or digest(previous["prepared_payload"]) != previous["request_hash"]):
                        raise ValueError("api_compensation_business_origin_changed")
                    previous_id = origin["batch_id"]
                    previous_head = None
                    page_cache.clear()
                payload = previous["prepared_payload"]
                if (payload["mapper"] != target_payload["mapper"]
                        or payload["business_receipts"][source]["schema_before"]
                        != target_receipts[source]["schema_before"]):
                    raise ValueError("api_compensation_business_schema_changed")
                if "business_set" in payload:
                    if previous_head is None:
                        previous_head = await stage.head(payload["business_set"]["set_id"], user=user)
                        if previous_head["content_root"] != payload["business_set"]["content_root"]:
                            raise ValueError("api_compensation_business_origin_changed")
                    candidate = await stage.candidate_at(
                        payload["business_set"]["set_id"], source, origin["index"], user=user,
                        proof=previous_head, page_cache=page_cache)
                else:
                    try:
                        candidate = payload["business"][source][origin["index"]]
                    except (KeyError, IndexError, TypeError):
                        raise ValueError("api_compensation_business_origin_changed") from None
                if (digest(candidate["identity"]) != member["key"]
                        or digest(candidate) != origin["hash"]):
                    raise ValueError("api_compensation_business_origin_changed")
                if count:
                    mapped.update(b",")
                mapped.update(encoded(candidate))
                count += 1
                chunk.append(candidate)
                if len(chunk) == 250:
                    await stage.append(set_id, source, chunk, user=user)
                    chunk = []
            if chunk:
                await stage.append(set_id, source, chunk, user=user)
            mapped.update(b"]")
            mapped_hash = mapped.hexdigest()
            receipts[source] = {
                "complete": True, "pages_expected": 1, "pages_received": 1,
                "provider_count": count, "received_count": count, "mapped_count": count,
                "mapped_hash": mapped_hash,
                "schema_before": target_receipts[source]["schema_before"],
                "schema_after": target_receipts[source]["schema_before"],
                "capture_hash": digest([str(batch_id), source, member_root]),
            }
            snapshots[source] = mapped_hash
        await stage.seal(set_id, user=user, receipts=receipts, snapshots=snapshots)
    except BaseException:
        await stage.fail(set_id, user=user)
        raise
    return set_id, member_root


async def verify_retained_business_set(pool, set_id, members, *, user):
    """A compensation reference must be exactly the audited historical members."""
    from .api_business_candidate_pages import ApiBusinessCandidatePages

    expected = {source: {} for source in ROLES}
    for member in members:
        origin = member.get("origin") or {}
        source = origin.get("source")
        if (source not in ROLES or member.get("kind") != ROLES[source]
                or not isinstance(member.get("key"), str)
                or not isinstance(origin.get("hash"), str)
                or member["key"] in expected[source]):
            raise ValueError("api_compensation_business_set_unproven")
        expected[source][member["key"]] = origin["hash"]
    store = ApiBusinessCandidatePages(pool)
    for source in ROLES:
        async for candidate in store.iter_source(set_id, source, user=user):
            key = digest(candidate["identity"])
            if expected[source].pop(key, None) != digest(candidate):
                raise ValueError("api_compensation_business_set_changed")
        if expected[source]:
            raise ValueError("api_compensation_business_set_changed")


async def seal_business_set(cur, batch_id, members):
    """Final short transaction only: never replace a published membership root."""
    await cur.execute(
        "insert into business_api_business_set_receipts(org_id,batch_id,member_count,member_hash) "
        "values('local',%s,%s,%s)",
        (batch_id, len(members), digest(members)),
    )
